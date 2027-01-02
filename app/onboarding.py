"""First run in the private macOS profile. No discovery, login or dispatch on save."""

import json
import os
import re
from threading import Lock
from urllib.parse import parse_qsl

from starlette.concurrency import run_in_threadpool
from starlette.responses import PlainTextResponse, RedirectResponse

from app.config import get_settings

FILE = "native-setup.json"
STEPS = ("home", "receive", "send", "guide")
DESTINATIONS = ("inbox", "address-book", "templates", "senders", "settings", "")
_lock = Lock()


class Invalid(ValueError):
    """Only these messages are safe to render."""


def read_state(data):
    path = data / FILE
    if path.is_symlink():
        raise ValueError("Invalid setup path")
    if not path.exists():
        return {"version": 1, "step": "home", "accounts": {}}
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or not path.is_file():
        raise ValueError("Private setup file required")
    state = json.loads(path.read_bytes())
    if (state.get("version") != 1 or state.get("step") not in (*STEPS, "done")
            or not isinstance(state.get("accounts"), dict)):
        raise ValueError("Invalid setup file")
    background = state.get("background", [])
    if (not isinstance(background, list) or len(background) > 4
            or any(not isinstance(a, str) or a not in state["accounts"] for a in background)
            or len(set(background)) != len(background)):
        raise ValueError("Invalid background selection")
    for cfg in state["accounts"].values():
        if (not isinstance(cfg, dict) or not isinstance(cfg.get("port"), int)
                or not all(isinstance(cfg.get(k), str) and cfg[k]
                           for k in ("username", "host", "native_secret"))):
            raise ValueError("Invalid local inbox")
    return state


def show_on_launch():
    cfg = get_settings()
    data = cfg.data_dir
    if (data / FILE).is_file():
        return read_state(data)["step"] != "done"
    db = data / "workbench.db"
    return not (cfg.workbench_inboxes or (db.exists() and db.stat().st_size))


def _save(data, state, step):
    import tempfile

    if state["step"] != "done":
        state["step"] = step
    fd, tmp = tempfile.mkstemp(dir=data, prefix=".setup-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(state, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, data / FILE)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _number(value, low, high, label):
    if not re.fullmatch("[0-9]{1,5}", value) or not low <= int(value) <= high:
        raise Invalid(f"{label}请填写 {low} 至 {high} 之间的整数。")
    return int(value)


def _identity(form):
    from email_validator import validate_email, EmailNotValidError

    try:
        address = validate_email(form.get("email", "").strip(), check_deliverability=False,
                                 allow_smtputf8=False, test_environment=True).ascii_email.lower()
    except EmailNotValidError:
        raise Invalid("请检查邮箱地址，例如 name@example.com。") from None
    host = form.get("host", "").strip().lower()
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if len(host) > 253 or not re.fullmatch(rf"(?:{label}\.)+[a-z]{{2,63}}", host):
        raise Invalid("请填写服务商提供的服务器域名，不含网址前缀、端口或路径。")
    username = form.get("username", "").strip() or address
    if len(username) > 254 or not username.isprintable():
        raise Invalid("请检查登录名。")
    password = form.get("password", "")
    if len(password) > 1024 or (password and (not password.strip() or not password.isprintable())):
        raise Invalid("请检查客户端授权码，去掉换行或控制字符。")
    port = _number(form.get("port", ""), 1, 65535, "端口")
    return address, host, port, username, password


def _inbox(cfg, state, form):
    from app.services import inbox
    from app.services.secrets import encrypt_secret

    removing = form["action"] == "forget"
    if removing:
        address = form.get("account")
        if (form.get("confirm") != "yes" or address not in state["accounts"]
                or state["accounts"][address] != cfg.workbench_inboxes.get(address)):
            raise Invalid("请确认要移除的本机收件配置。")
    else:
        address, host, port, username, password = _identity(form)
        if not password:
            raise Invalid("收件需要客户端授权码，可先跳过此步。")
        for alias, info in cfg.workbench_inboxes.items():
            if (alias.casefold() == address.casefold() or
                    (info.get("host", "").lower(), str(info.get("port", 993)), info.get("username"))
                    == (host, str(port), username)):
                raise Invalid("此收件邮箱已添加。如需更换授权码，请先移除原收件配置。")
    if cfg.workbench_idle_account == address:
        raise Invalid("此账户由后台收件配置管理，不能在此修改。")
    if not inbox.gate.acquire(blocking=False):
        raise Invalid("收件连接正在使用，请稍后再试。")
    try:
        if removing:
            if address in state.get("background", []):
                state["background"].remove(address)
            del state["accounts"][address]
        else:
            state["accounts"][address] = dict(host=host, port=port, username=username,
                                              native_secret=encrypt_secret(password))
            if form.get("background") == "yes":
                _choose(cfg, state, address, True)
        _save(cfg.data_dir, state, "home" if removing else "send")
        get_settings.cache_clear()
    finally:
        inbox.gate.release()


def _sender_values(form, pairs):
    from app.services.sender_windows import parse_sender_windows_text, validate_sender_timezone
    from datetime import time

    address, host, port, username, password = _identity(form)
    name = form.get("name", "").strip()
    if not name or not name.isprintable() or len(name) > 100:
        raise Invalid("请填写收件人看到的发件人姓名。")
    if port not in (465, 587):
        raise Invalid("发件服务器请选择 465 或 587。")
    try:
        zone = validate_sender_timezone(form.get("custom_zone" if form.get("zone") == "other" else "zone", ""))
    except ValueError:
        raise Invalid("请选择市场时区，或输入 Europe/London 这样的时区名。") from None
    if (not 1 <= len(pairs) <= 8 or
            not all(re.fullmatch(r"[0-9]{2}:[0-9]{2}", t) for pair in pairs for t in pair)):
        raise Invalid("请填写 1 至 8 组完整的开始和结束时间。")
    try:
        windows = parse_sender_windows_text(",".join(a + "-" + b for a, b in pairs))
    except ValueError:
        raise Invalid("结束时间需晚于开始时间。各时段不能跨天、重叠或首尾相接。") from None
    first = json.loads(windows)[0]
    daily = _number(form.get("daily", ""), 1, 10000, "每日上限")
    if form.get("mode") == "fixed":
        low = high = _number(form.get("fixed", ""), 1, 1440, "间隔")
    elif form.get("mode") == "random":
        low = _number(form.get("low", ""), 1, 1440, "最短间隔")
        high = _number(form.get("high", ""), low, 1440, "最长间隔")
    else:
        raise Invalid("请选择固定或随机间隔。")
    return dict(name=name, email=address, smtp_host=host, smtp_port=port, smtp_username=username,
                smtp_password=password, password_env="", daily_limit=daily, zone=zone, windows=windows,
                start=time.fromisoformat(first["start"]), end=time.fromisoformat(first["end"]),
                delay_min=low * 60, delay_max=high * 60, enable_open_tracking=False)


def _check_new(address, exists):
    from app.catalog import PLACEHOLDER_SENDER_EMAIL

    if address == PLACEHOLDER_SENDER_EMAIL or exists:
        raise Invalid("此发件邮箱已存在或为系统示例。请到「发件邮箱」查看现有设置。")


def _insert(values):
    from sqlmodel import Session, select, func
    from app.db import engine
    from app.main import store_sender
    from app.models import SenderAccount

    with Session(engine) as session:
        address = values["email"]
        _check_new(address, session.exec(
            select(SenderAccount.id).where(func.lower(SenderAccount.email) == address)
        ).first() is not None)
        store_sender(session, **values)


def _choose(cfg, state, address, enable):
    if cfg.workbench_idle_account:
        raise Invalid("后台收件由现有配置文件管理。")
    chosen = state.setdefault("background", [])
    if enable and address not in chosen:
        if len(chosen) >= 4:
            raise Invalid("已选 4 个后台收件邮箱。可保留手动刷新或先停用其中一个。")
        chosen.append(address)
    if not enable and address in chosen:
        chosen.remove(address)


def _apply(form, sender, first_run, *, local=False, running=()):
    with _lock:
        cfg = get_settings()
        state = read_state(cfg.data_dir)
        if not (cfg.data_dir / FILE).exists() and not first_run:
            state["step"] = "done"
        action = form["action"]
        if action == "background":
            address = form.get("account")
            if (address not in state["accounts"]
                    or state["accounts"][address] != cfg.workbench_inboxes.get(address)
                    or form.get("enable") not in ("yes", "no")):
                raise Invalid("请检查收件邮箱。")
            _choose(cfg, state, address, form["enable"] == "yes")
            _save(cfg.data_dir, state, state["step"])
            get_settings.cache_clear()
            return "/welcome?step=receive&saved=background"
        if action == "forget" and form.get("account") in running:
            raise Invalid("请先停用后台收件并完全退出后重新打开，再移除此邮箱。")
        if action == "finish":
            dest = form.get("dest", "inbox")
            if dest not in DESTINATIONS:
                raise Invalid("请选择工作区入口。")
            _save(cfg.data_dir, state, "done")
            return "/" + dest
        if action == "send":
            if local:
                from app.first_catalog import add_sender
                from app.entry import _requires_recovery

                if not add_sender(sender, _check_new, _requires_recovery):
                    return None
            else:
                _insert(sender)
            try:
                _save(cfg.data_dir, state, "guide")
            except OSError:
                raise Invalid("发件邮箱已保存，但无法记录进度。请从「发件邮箱」查看，不要重复添加。") from None
            return "/welcome?step=guide&saved=send"
        _inbox(cfg, state, form)
        return "/welcome?step=" + ("receive&saved=forget" if action == "forget" else "send&saved=receive")


def _render(request, step, form, pairs, error):
    from app.entry import templates

    cfg = get_settings()
    state = read_state(cfg.data_dir)
    if step not in STEPS:
        step = state["step"] if state["step"] in STEPS else "home"
    local = [a for a, v in state["accounts"].items() if cfg.workbench_inboxes.get(a) == v]
    # Never pass credentials, settings objects or full account records into the template.
    values = {k: form[k] for k in ("name", "email", "host", "port", "username", "zone", "custom_zone", "daily",
                                     "mode", "fixed", "low", "high") if k in form}
    if step == "send" and local:
        values.setdefault("email", local[-1])
    owner = getattr(request.app.state, "watcher", None)
    data = dict(imported=state.get("imported_preview") and state["step"] != "done",
                managed=bool(cfg.workbench_idle_account), chosen=state.get("background", []),
                running=tuple(owner.workers) if owner else (), step=step, values=values, error=error, local=local, accounts=list(cfg.workbench_inboxes),
                pairs=pairs[:8] or [("09:30", "11:30"), ("14:00", "16:30")],
                saved=request.query_params.get("saved") if not error else "")
    return templates.TemplateResponse(request, "welcome.html", data, status_code=422 if error else 200,
                                      headers={"Cache-Control": "no-store"})


async def page(request):
    if not request.scope.get("wb_native") or not get_settings().dry_run_email:
        return PlainTextResponse("Private setup only", 403)
    step = request.query_params.get("step")
    form, pairs, error = {}, [], ""
    if request.method == "POST":
        if (request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded"
                or not re.fullmatch(r"[0-9]{1,5}", request.headers.get("content-length", ""))
                or int(request.headers["content-length"]) > 16384):
            return PlainTextResponse("Invalid form", 400)
        try:
            fields = parse_qsl((await request.body()).decode(), keep_blank_values=True,
                               max_num_fields=40, errors="strict", strict_parsing=True)
            starts, ends = [], []
            for key, value in fields:
                if key == "start":
                    starts.append(value)
                elif key == "end":
                    ends.append(value)
                elif key not in form:
                    form[key] = value
                else:
                    raise ValueError
            pairs = list(zip(starts, ends, strict=True))
            if form.get("action") not in ("receive", "forget", "send", "finish", "background"):
                raise ValueError
        except ValueError:
            return PlainTextResponse("Invalid form", 400)
        step = {"background": "receive", "forget": "receive", "finish": "home"}.get(form["action"], form["action"])
        try:
            sender = None
            if form["action"] == "send":
                from app.entry import core

                sender = await run_in_threadpool(_sender_values, form, pairs)
                async with core.lock:
                    if core.app is None and not core.failed:
                        result = await run_in_threadpool(_apply, form, sender, request.app.state.welcome, local=True)
                        if result is not None:
                            return RedirectResponse(result, 303, headers={"Cache-Control": "no-store"})
                # Only a declined, unwritten insert may use the canonical path.
                await core.activate()
            owner = getattr(request.app.state, "watcher", None)
            result = await run_in_threadpool(_apply, form, sender, request.app.state.welcome,
                                             running=tuple(owner.workers) if owner else ())
            return RedirectResponse(result, 303, headers={"Cache-Control": "no-store"})
        except Invalid as exc:
            error = str(exc)
        except Exception:
            # Neither SQL parameter dumps nor submitted credentials belong in a UI or log.
            error = "无法确认保存结果。请检查本机目录和已有设置，确认后再试。"
    return await run_in_threadpool(_render, request, step, form, pairs, error)
