"""Render the tables from comparable raw driver outputs without trimming outliers."""

import json
import math
from pathlib import Path

directory = Path(__file__).resolve().parent / "results"


def read(name):
    return json.loads((directory / (name + ".json")).read_text())


def pair(a):
    return " / ".join(f"{v:.1f}" for v in a)


def ranks(a):
    return pair([sorted(a)[math.ceil(q * len(a)) - 1] for q in (0.5, 0.95)])


def mib(n):
    return f"{n / 1048576:.1f}"


print(
    "# 匹配基准表\n\n时间单位为毫秒，内存为 MiB。双数值按 P50 / P95 排列。原始 JSON 记录每个样本。\n"
)
names = ["linux-605", "linux-610", "docker-605", "docker-610", "linux-eager"]
print(
    "|运行环境|首轮 ready|ready 分位|启动加首页分位|空闲 RSS / PSS|空闲线程|CPU 增量|主线程自愿切换|读 / 写调用|存储读 / 写字节|页面全跑后 RSS / PSS|最高 VmHWM|\n|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
)
for name in names:
    j = read(name)
    row = j["runs"][0]
    active = row["active"]
    d = row["idle_delta"]
    idle = row["idle"]
    peak = max(r["active"]["peak_rss"] for r in j["runs"])
    print(
        f"|[{name}](results/{name}.json)|{row['ready_ms']:.1f}|{pair(j['ready_p50_p95'])}|{pair(j['startup_dashboard_p50_p95'])}|{mib(idle['rss'])} / {mib(idle['pss'])}|{idle['threads']}|{d['cpu_ms']}|{d['voluntary']}|{d['read_count']} / {d['write_count']}|{d['read_bytes']} / {d['write_bytes']}|{mib(active['rss'])} / {mib(active['pss'])}|{mib(peak)}|"
    )
for env in ("linux", "docker"):
    a = read(env + "-605")
    b = read(env + "-610")
    print(
        f"\n{env} 的空闲 RSS、PSS、启动耗时中位数分别缩为原来的 "
        + "、".join(
            f"{100 * y / x:.1f}%"
            for x, y in [
                (a["runs"][0]["idle"][k], b["runs"][0]["idle"][k])
                for k in ("rss", "pss")
            ]
            + [(a["ready_p50_p95"][0], b["ready_p50_p95"][0])]
        )
        + "。"
    )
    print("\n|页面|6.0.5 首次|6.1 首次|6.0.5 重复|6.1 重复|\n|---|---:|---:|---:|---:|")
    for path in b["first_p50_p95"]:
        print(
            "|"
            + path
            + "|"
            + "|".join(
                pair(j[k][path]) if path in j[k] else "无"
                for k in ("first_p50_p95", "repeat_p50_p95")
                for j in (a, b)
            )
            + "|"
        )
print("\n## 浏览器单列\n")
for name in names[:2]:
    j = read(name)["runs"][0]["browser"]
    print(
        f"{name} 的 Chromium {j['version']} 进程树从空标签 {mib(j['blank_pss'])} MiB PSS 变为全路径访问后的 {mib(j['open_pss'])} MiB PSS。\n"
    )
    print("|已预热服务页面|首次导航|后五次导航|\n|---|---:|---:|")
    for k, v in j.items():
        if k.startswith("/"):
            print(f"|{k}|{v[0]:.1f}|{ranks(v[1:])}|")
    print()
j = read("mail")
print("## 收件与代理\n")
print(
    f"浏览器点击至 50 封信头可见 {j['click_sync50_ms']:.1f} ms，期间服务 CPU 增加 {j['sync_delta']['cpu_ms']} ms。补齐 4 封 {j['recover_four_ms']:.1f} ms。"
)
print(
    f"\nstdio 初始化 {j['mcp_init_ms']:.1f} ms，检索 {ranks(j['mcp_search_ms'])} ms，空增量刷新 {ranks(j['mcp_sync_no_change_ms'])} ms。助手进程 RSS {mib(j['mcp']['rss'])} MiB、PSS {mib(j['mcp']['pss'])} MiB、累计 CPU {j['mcp']['cpu_ms']} ms。"
)
print(
    f"\nHermes 接口模拟宿主注册耗时 {j['plugin_register_ms']:.1f} ms，检索 {ranks(j['plugin_search_ms'])} ms。注册及十次调用后宿主 RSS 变化 {mib(j['plugin_host_delta']['rss'])} MiB，CPU 增量 {j['plugin_host_delta']['cpu_ms']} ms。宿主已经导入 Python 及测量工具，不能据此推算真实 Hermes 总开销。"
)
