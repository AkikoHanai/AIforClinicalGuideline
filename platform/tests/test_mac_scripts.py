"""統括委員長が Mac で実行するスクリプト(deploy_portal.sh、setup_portal.sh、fetch.sh)は、リポジトリの .venv を自分で使う。
2026-12-01: ターミナルを開き直して (.venv) が付いていない状態で実行し、「No module named 'boto3'」「No module named 'aws_cdk'」で止まったため。"""
import os, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HELPER = os.path.join(ROOT, "platform", "portal", "scripts", "venv.sh")


def run(root, *mods, path=None):
    env = {**os.environ, **({"PATH": path} if path else {})}; env.pop("VIRTUAL_ENV", None)
    return subprocess.run(["bash", "-c", 'set -euo pipefail; source "$0" "$@"; echo "PY=$(command -v python3)"; echo "VENV=${VIRTUAL_ENV:-}"', HELPER, str(root), *mods], capture_output=True, text=True, env=env)


def test_scripts_use_the_repository_venv(tmp_path):
    for f, mods in (("deploy_portal.sh", "aws_cdk boto3"), ("setup_portal.sh", "boto3"), ("fetch.sh", "boto3")):
        s = open(os.path.join(ROOT, f), encoding="utf-8").read()
        assert "platform/portal/scripts/venv.sh" in s and mods in s and s.index("venv.sh") < min(s.index(x) for x in ("python3 ", "cdk deploy") if x in s), f   # Python を使う前に、.venv を選ぶ
    # .venv がないとき: 今の python3 をそのまま使う。部品があれば、通る
    r = run(tmp_path, "json"); assert r.returncode == 0 and "VENV=\n" in r.stdout, r
    # 部品がないとき: 入れるためのコマンドを表示して、止まる(Traceback を出さない)
    r = run(tmp_path, "json", "no_such_part_xyz"); assert r.returncode == 1 and "Python の部品 no_such_part_xyz が" in r.stdout and ".venv/bin/pip install -r platform/portal/infra/requirements.txt boto3" in r.stdout and "Traceback" not in r.stdout + r.stderr
    # .venv があるとき: (.venv) が付いていなくても、.venv の python3 を使う
    venv = tmp_path / ".venv" / "bin"; venv.mkdir(parents=True); os.symlink(sys.executable, venv / "python3")
    r = run(tmp_path, "json"); assert r.returncode == 0 and f"PY={venv}/python3" in r.stdout and f"VENV={tmp_path}/.venv" in r.stdout, r
    # .venv の python3 が壊れているとき(作った Python が消えた): 使わない
    os.remove(venv / "python3"); os.symlink("/no/such/python", venv / "python3")
    r = run(tmp_path, "json"); assert r.returncode == 0 and "VENV=\n" in r.stdout, r
