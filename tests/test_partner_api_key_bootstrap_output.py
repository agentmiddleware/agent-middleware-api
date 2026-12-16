"""SEL-828: bootstrap human summary must not leak api_key onto non-TTY stdout.

--key-only and --json remain explicit opt-ins that emit the key. The default
human summary path never prints the full secret: non-TTY refuses without
--key-file; TTY writes a 0600 tempfile (or --key-file).
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import scripts.partner_api_key_bootstrap as bootstrap


class _FakeResponse:
    def __init__(self, payload: dict):
        self.status_code = 200
        self._payload = payload
        self.text = ""

    def json(self) -> dict:
        return self._payload


class _FakeClient:
    def __init__(self, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, path):
        return _FakeResponse({})

    def post(self, path, json):
        if path == "/v1/billing/wallets/sponsor":
            return _FakeResponse({"wallet_id": "wal_sponsor"})
        if path == "/v1/billing/wallets/agent":
            return _FakeResponse({"wallet_id": "wal_agent"})
        return _FakeResponse(
            {
                "api_key": "amw_live_once_only_secret_value",
                "key_id": "key_1",
                "key_prefix": "amw_live_",
            }
        )


FULL_API_KEY = "amw_live_once_only_secret_value"
BOOTSTRAP_SECRET = "synthetic-bootstrap-secret-never-print"


def _run_main(monkeypatch, capsys, *extra_args: str, tty: bool | None = None):
    monkeypatch.setenv("BOOTSTRAP_KEY", BOOTSTRAP_SECRET)
    monkeypatch.setattr(bootstrap.httpx, "Client", _FakeClient)
    arguments = [
        "partner_api_key_bootstrap.py",
        "--api-url",
        "https://api.example.test",
        "--sponsor-name",
        "Synthetic Partner",
        "--agent-id",
        "synthetic-agent",
        *extra_args,
    ]
    monkeypatch.setattr(sys, "argv", arguments)
    if tty is not None:
        monkeypatch.setattr(sys.stdout, "isatty", lambda: tty)
    try:
        code = bootstrap.main()
    except SystemExit as exc:
        raw = exc.code
        if raw is None:
            code = 0
        elif isinstance(raw, int):
            code = raw
        else:
            # Match interpreter behavior: string SystemExit is written to stderr.
            print(str(raw), file=sys.stderr)
            code = 1
    return code, capsys.readouterr()


def test_human_summary_non_tty_stdout_omits_full_api_key(monkeypatch, capsys):
    """Captured (non-TTY) human summary must not contain the full api_key."""
    code, captured = _run_main(monkeypatch, capsys, tty=False)
    # Without --key-file the script must refuse rather than print the secret.
    assert code != 0
    assert FULL_API_KEY not in captured.out
    assert FULL_API_KEY not in captured.err
    assert BOOTSTRAP_SECRET not in captured.out + captured.err
    assert "--key-only" in captured.err or "--json" in captured.err
    assert "--key-file" in captured.err


def test_key_only_still_emits_api_key(monkeypatch, capsys):
    code, captured = _run_main(monkeypatch, capsys, "--key-only", tty=False)
    assert code == 0
    assert captured.out == f"{FULL_API_KEY}\n"
    assert BOOTSTRAP_SECRET not in captured.out + captured.err


def test_json_still_emits_api_key(monkeypatch, capsys):
    code, captured = _run_main(monkeypatch, capsys, "--json", tty=False)
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["api_key"] == FULL_API_KEY
    assert BOOTSTRAP_SECRET not in captured.out + captured.err


def test_key_file_writes_0600_and_keeps_key_off_stdout(
    monkeypatch, capsys, tmp_path: Path
):
    key_path = tmp_path / "partner.api_key"
    code, captured = _run_main(
        monkeypatch,
        capsys,
        "--key-file",
        str(key_path),
        tty=False,
    )
    assert code == 0
    assert FULL_API_KEY not in captured.out
    assert BOOTSTRAP_SECRET not in captured.out + captured.err
    assert key_path.is_file()
    assert key_path.read_text(encoding="utf-8").strip() == FULL_API_KEY
    mode = stat.S_IMODE(os.stat(key_path).st_mode)
    assert mode == 0o600
    assert "amw_live_" in captured.out  # key_prefix still shown
    assert str(key_path) in captured.out


def test_human_summary_tty_writes_temp_key_file_not_stdout(monkeypatch, capsys):
    code, captured = _run_main(monkeypatch, capsys, tty=True)
    assert code == 0
    assert FULL_API_KEY not in captured.out
    assert BOOTSTRAP_SECRET not in captured.out + captured.err
    assert "written to " in captured.out
    assert "amw_live_" in captured.out
    # Extract path from summary line and confirm 0600 contents.
    marker = "api_key (once):     written to "
    line = next(ln for ln in captured.out.splitlines() if marker in ln)
    key_path = Path(line.split(marker, 1)[1].split(" (mode 0600)", 1)[0])
    assert key_path.is_file()
    assert key_path.read_text(encoding="utf-8").strip() == FULL_API_KEY
    mode = stat.S_IMODE(os.stat(key_path).st_mode)
    assert mode == 0o600
    key_path.unlink(missing_ok=True)


def test_key_file_existing_path_refuses_before_provision(
    monkeypatch, capsys, tmp_path: Path
):
    """O_EXCL reservation must fail before minting when PATH already exists."""
    key_path = tmp_path / "exists.api_key"
    key_path.write_text("preexisting\n", encoding="utf-8")
    provisioned = {"called": False}

    def boom(**kwargs):
        provisioned["called"] = True
        raise AssertionError("provision must not run when key-file exists")

    monkeypatch.setattr(bootstrap, "provision", boom)
    code, captured = _run_main(
        monkeypatch,
        capsys,
        "--key-file",
        str(key_path),
        tty=False,
    )
    assert code != 0
    assert provisioned["called"] is False
    assert key_path.read_text(encoding="utf-8") == "preexisting\n"
