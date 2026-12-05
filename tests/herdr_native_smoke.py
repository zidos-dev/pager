"""Opt-in offline integration: python3 tests/herdr_native_smoke.py.

Runs installed Herdr against synthetic native executables in a fresh HOME.
No provider executable, credentials, or existing socket is used.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_zidos_pager import WebEnv
import zidos_pager as pager

FAKE = r'''
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <termios.h>
int main(void) {
    struct termios t;
    tcgetattr(0, &t); cfmakeraw(&t); tcsetattr(0, TCSANOW, &t);
    setbuf(stdout, NULL);
    FILE *capture = fopen(getenv("PAGER_SYNTHETIC_CAPTURE"), "ab");
    printf("\033[?2004hOpenAI Codex (v0.1)\r\nAntigravity Gemini Grok\r\n? for shortcuts\r\n› ");
    char c;
    while (read(0, &c, 1) == 1) {
        fputc(c, capture); fflush(capture);
        if (c == '\r') printf("\r\nRECEIVED\r\n› ");
        else if (c == '\n') printf("\r\n");
        else putchar(c);
    }
    return 0;
}
'''


def main():
    binary = shutil.which("herdr")
    assert binary and shutil.which("cc"), "requires installed herdr and C compiler"
    with tempfile.TemporaryDirectory(prefix="pager-herdr-native-") as directory:
        root = Path(directory)
        (root / "bin").mkdir()
        (root / "fake.c").write_text(FAKE)
        subprocess.run(["cc", str(root / "fake.c"), "-o", str(root / "bin/codex")], check=True)
        for kind in ("agy", "grok"):
            shutil.copy2(root / "bin/codex", root / "bin" / kind)
        (root / "shell").write_text(
            '#!/bin/sh\nexport HOME="' + str(root) + '"\nexport PATH="' + str(root / "bin")
            + ':"/usr/bin:/bin\nexec /bin/bash --noprofile --norc -i\n')
        (root / "shell").chmod(0o755)
        (root / "config.toml").write_text(
            '[update]\nversion_check = false\nmanifest_check = false\n[terminal]\ndefault_shell = '
            + json.dumps(str(root / "shell")) + '\nshell_mode = "non_login"\n')
        # An allowlist keeps host provider credentials and inherited Herdr context out.
        env = dict(HOME=str(root), XDG_CONFIG_HOME=str(root / ".config"),
                   HERDR_CONFIG_PATH=str(root / "config.toml"), SHELL="/bin/bash",
                   PATH=str(root / "bin") + ":/usr/bin:/bin", TERM="xterm-256color",
                   PAGER_SYNTHETIC_CAPTURE=str(root / "capture"),
                   HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9",
                   ALL_PROXY="http://127.0.0.1:9")
        def cli(*args):
            result = subprocess.run([binary, "--session", "pager-test", *args], env=env,
                                    cwd=root, capture_output=True, text=True, timeout=15)
            assert result.returncode == 0, result.stderr
            return json.loads(result.stdout) if result.stdout.startswith("{") else result.stdout
        with open(root / "server.log", "w") as log:
            process = subprocess.Popen([binary, "--session", "pager-test", "server"],
                                       env=env, cwd=root, stdout=log, stderr=log)
            case = unittest.TestCase()
            try:
                path = root / ".config/herdr/sessions/pager-test/herdr.sock"
                for _ in range(100):
                    if path.exists():
                        break
                    assert process.poll() is None, (root / "server.log").read_text()
                    time.sleep(.1)
                assert path.exists(), "isolated socket did not appear"
                for index, kind in enumerate(("codex", "agy", "grok"), 1):
                    cli("workspace", "create", "--cwd", str(root), "--label", "synthetic-" + kind)
                    time.sleep(.5)
                    cli("agent", "start", "synthetic-" + kind, "--kind", kind,
                        "--pane", f"w{index}:p1", "--timeout", "5000")
                web = WebEnv(case)
                test = web.e
                test.bot.herdr = pager.HerdrClient(str(path))
                rows = test.bot.herdr_sessions()
                assert {row["provider"] for row in rows} == {"codex", "agy", "grok"}, rows
                test.bot.known.update({row["id"]: row for row in rows})
                row = next(row for row in rows if row["provider"] == "codex")
                assert not row["capabilities"]["reply"], row
                result = test.bot.api_send(1, row["id"], "must not be submitted", "native-smoke", row["binding"])
                assert not result["ok"], result
                assert (root / "capture").read_bytes() == b"", "read-only backend wrote input"
                status, screen, _ = web.req("GET", "/api/session/" + row["id"] + "/screen?binding=" + row["binding"])
                assert status == 200 and "OpenAI Codex" in screen["screen"], screen
                assert screen["binding"] == row["binding"], screen
                print(json.dumps({"providers": sorted(row["provider"] for row in rows),
                                  "stock_protocol_read_only": True, "prompt_input_bytes": 0,
                                  "bound_local_api_screen": "ok", "real_provider_calls": 0}))
            finally:
                case.doCleanups()
                if process.poll() is None:
                    cli("server", "stop")
                    process.wait(timeout=10)


if __name__ == "__main__":
    main()
