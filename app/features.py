"""Thin HTTP entry points. Feature code is loaded only when its route is used."""

from urllib.parse import quote, urlencode

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from app.config import get_settings
from app.mail_store import has_table, transaction
from app.version import APP_VERSION


def install(app, templates):
    def page(template, request, **values):
        return templates.TemplateResponse(
            request,
            template + ".html",
            dict(
                app_version=APP_VERSION,
                live_enabled=bool(getattr(request.app.state, "watcher", None)),
                **values,
            ),
            headers={"Cache-Control": "no-store", "Referrer-Policy": "same-origin"},
        )

    def inbox_page(
        request: Request,
        account: str = "",
        q: str = "",
        before: int = 0,
        unread: bool = False,
        item: int = 0,
        note: str = "",
    ):
        from app.services import inbox

        accounts = inbox.accounts()
        account = account or next(iter(accounts), "")
        owner = getattr(request.app.state, "watcher", None)
        live = account in accounts and owner and account in owner.workers
        revision = watch = ""
        ended = False
        if live:
            # Sample before the read so a commit racing rendering cannot be lost.
            revision, watch, ended = owner.workers[account].channel.view()
        rows, thread, content, selected = [], [], None, None
        candidate = None
        try:
            if account:
                rows = inbox.search(account, q, before, unread)
            if item:
                selected = inbox.message(account, item)
                thread = inbox.thread(account, item)
                candidate = inbox.reply_candidate(account, item)
                content = inbox.read(account, item)
        except inbox.MailError as exc:
            note = str(exc)
        base = "/inbox?" + urlencode(dict(account=account, q=q, unread=int(unread)))
        return page(
            "inbox",
            request,
            rows=rows,
            accounts=accounts,
            watch=watch,
            ended=ended,
            revision=revision,
            account=account,
            base=base,
            selected=selected,
            candidate=candidate,
            thread=thread,
            content=content,
            note=note,
            q=q,
            before=before,
            unread=unread,
        )

    async def inbox_changes(request):
        account = request.query_params.get("account")
        settings = get_settings()
        owner = getattr(request.app.state, "watcher", None)
        if (
            not account
            or not owner or account not in owner.workers
            or account not in settings.workbench_inboxes
            or request.headers.get("x-workbench-view") != "inbox"
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            raise HTTPException(404)
        from starlette.responses import StreamingResponse
        notification = owner.workers[account].channel.notification

        return StreamingResponse(
            notification(request.query_params.get("seen")),
            media_type="text/plain",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    def inbox_action(account: str, action: str, item: int = 0):
        from app.services import inbox

        try:
            if action in ("read", "unread"):
                inbox.mark(account, item, action == "unread")
                note = "已更新本地阅读状态。"
            elif action in ("sync", "older"):
                result = inbox.sync(account, action == "older")
                note = f"已索引 {result['received']} 封邮件。"
                if result["more_possible"]:
                    note += "本次已达 50 封上限，可继续刷新或加载更早邮件。"
            else:
                raise HTTPException(400)
        except inbox.MailError as exc:
            note = str(exc)
        return RedirectResponse(
            "/inbox?" + urlencode(dict(account=account, note=note)), 303
        )

    def inbox_file(account: str, item: int, section: str):
        from app.services import inbox

        try:
            name, data = inbox.read(account, item, section)
        except inbox.MailError as exc:
            raise HTTPException(409, str(exc)) from exc
        safe = (
            "".join(c for c in name if c.isprintable() and c not in "/\\").strip(". ")
            or "attachment"
        )
        return Response(
            data,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + quote(safe, safe=""),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    def address_page(
        request: Request,
        source: str = "local",
        q: str = "",
        p: int = 1,
        category: str = "",
        sender: int = 0,
        note: str = "",
    ):
        from app.services import address_book as book

        sources = {"local": "本地通讯录", "crm": "工作台 CRM（只读）"}
        sources.update(
            {
                k: k + "（外部只读）"
                for k in get_settings().workbench_books
                if k not in sources
            }
        )
        with transaction() as db:
            senders = (
                db.execute(
                    "SELECT sender_account_id,email FROM sender_accounts ORDER BY email"
                ).fetchall()
                if has_table(db, "sender_accounts")
                else []
            )
        try:
            rows = book.search(source, q, p, category, sender)
        except ValueError as exc:
            rows, note = [], str(exc)
        base = "/address-book?" + urlencode(
            dict(source=source, q=q, category=category, sender=sender)
        )
        return page(
            "address_book",
            request,
            sources=sources,
            source=source,
            q=q,
            p=p,
            base=base,
            note=note,
            category=category,
            sender=sender,
            senders=senders,
            rows=rows[: book.SIZE],
            more=len(rows) > book.SIZE,
        )

    def save_card(name: str, email: str, category: str = "", sender: int = 0):
        from app.services.address_book import save

        try:
            note = (
                "联系人已保存。"
                if save(name, email, category, sender)
                else "此邮箱已存在，原记录已保留。"
            )
        except ValueError as exc:
            note = str(exc)
        return RedirectResponse("/address-book?" + urlencode(dict(note=note)), 303)

    def route(path, method, handler):
        # Starlette routes work with both the standalone shell and desktop FastAPI.
        from inspect import Parameter, signature

        params = signature(handler).parameters

        async def endpoint(request):
            values = await request.form() if method == "POST" else request.query_params
            args = {}
            for name, param in params.items():
                if name == "request":
                    args[name] = request
                elif name in values:
                    value = values[name]
                    if not isinstance(value, str):
                        raise HTTPException(422)
                    if param.annotation is int:
                        if not value.isdecimal() or len(value) > 18:
                            raise HTTPException(422)
                        value = int(value)
                    elif param.annotation is bool:
                        value = value.lower() in ("true", "1", "on")
                    args[name] = value
                elif param.default is Parameter.empty:
                    raise HTTPException(422)
            return await run_in_threadpool(handler, **args)

        app.add_route(path, endpoint, methods=[method], name=handler.__name__)

    route("/inbox", "GET", inbox_page)
    route("/inbox", "POST", inbox_action)
    app.add_route("/inbox/changes", inbox_changes, methods=["GET"])
    route("/inbox/file", "GET", inbox_file)
    route("/address-book", "GET", address_page)
    route("/address-book", "POST", save_card)
