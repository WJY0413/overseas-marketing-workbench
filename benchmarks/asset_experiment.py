"""DISPOSABLE checkout only. Inline unchanged CSS and brand for the mail document."""

import base64
from pathlib import Path
import sys
import subprocess


def prepare():
    root = Path(sys.argv[1]).resolve()
    if root == Path(__file__).resolve().parents[1] or not (root / ".git").is_file():
        raise SystemExit("Pass a new detached worktree")

    def git(*cmd):
        return subprocess.check_output(
            ["git", "-C", str(root), *cmd], text=True
        ).strip()

    if (
        git("branch", "--show-current")
        or git("status", "--porcelain")
        or git("rev-parse", "HEAD") != "7bc17bd15709fff14089ede4d91dc41891b0c588"
    ):
        raise SystemExit("Only an untouched detached RC2 test worktree is supported")
    app = root / "app"
    mail = app / "templates/_mail.html"
    nav = app / "templates/_nav.html"
    css = (app / "static/mail.css").read_text()
    logo = base64.b64encode((app / "static/workbench.png").read_bytes()).decode("ascii")
    assert "</style" not in css.lower() and "{{" not in css
    tag = '<link rel="stylesheet" href="/static/mail.css?v={{ app_version }}">'
    assert tag in mail.read_text() and "/static/workbench.png" in nav.read_text()
    mail.write_text(
        mail.read_text().replace(
            tag, "{% set packed_mail = true %}\n<style>" + css + "</style>"
        )
    )
    nav.write_text(
        nav.read_text().replace(
            "/static/workbench.png",
            "{% if packed_mail %}data:image/png;base64,"
            + logo
            + "{% else %}/static/workbench.png{% endif %}",
        )
    )


if __name__ == "__main__":
    prepare()
