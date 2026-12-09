"""scripts/records-env.sh: the records API consumer credentials, read once from 1Password."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "records-env.sh"
BASH = shutil.which("bash")

STUB_OP = r"""#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
[ "$1 $2 $3" = "item get ai-job-search-records" ] && [ "$5" = "${WANT_VAULT}" ] || exit 1
cat <<'JSON'
{"category":"API_CREDENTIAL","fields":[
 {"id":"username","label":"username","value":"cid.access"},
 {"id":"credential","label":"credential","value":"s3cr'et"},
 {"id":"hostname","label":"hostname","value":"records.example.com"}]}
JSON
"""


def _bash_has_python3():
    if not BASH:
        return False
    return subprocess.run([BASH, "-c", "command -v python3"], capture_output=True).returncode == 0


@unittest.skipUnless(_bash_has_python3(), "needs bash with python3 on PATH")
class RecordsEnvScriptTests(unittest.TestCase):
    def run_script(self, **extra):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "bin").mkdir()
        op = tmp / "bin" / "op"
        op.write_text(STUB_OP, encoding="utf-8", newline="\n")
        op.chmod(0o755)
        (tmp / "scripts").mkdir()
        shutil.copy(SCRIPT, tmp / "scripts" / "records-env.sh")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CF_ACCESS_", "OP_VAULT"))}
        env.update({"STUB_LOG": str(tmp / "log"), "OP_SERVICE_ACCOUNT_TOKEN": "sa", "WANT_VAULT": "ai-job-search"})
        env.update(extra)
        env["PATH"] = f"{(tmp / 'bin').as_posix()}{os.pathsep}{env['PATH']}"
        subprocess.run([BASH, "scripts/records-env.sh"], cwd=tmp, env=env, check=True, capture_output=True)
        out = tmp / ".session" / "records-env"
        return (out.read_text(encoding="utf-8") if out.exists() else ""), tmp

    def test_maps_api_credential_fields_from_the_default_app_vault(self):
        text, _ = self.run_script()
        self.assertIn("export RECORDS_URL='https://records.example.com'", text)
        self.assertIn("export CF_ACCESS_CLIENT_ID='cid.access'", text)
        self.assertIn(r"export CF_ACCESS_CLIENT_SECRET='s3cr'\''et'", text)

    def test_op_vault_app_selects_the_vault(self):
        text, _ = self.run_script(OP_VAULT_APP="team-app", WANT_VAULT="team-app")
        self.assertIn("CF_ACCESS_CLIENT_ID='cid.access'", text)

    def test_noop_without_service_account_or_when_already_set(self):
        text, tmp = self.run_script(OP_SERVICE_ACCOUNT_TOKEN="")
        self.assertEqual(text, "")
        self.assertFalse((tmp / "log").exists())
        text, _ = self.run_script(CF_ACCESS_CLIENT_ID="already")
        self.assertEqual(text, "")


if __name__ == "__main__":
    unittest.main()
