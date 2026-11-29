"""邀请码管理 CLI。

用法：
  python tools/invite_cli.py init                 # 首次生成 3 个邀请码
  python tools/invite_cli.py new --label 张三 --uses 3 --days 30
  python tools/invite_cli.py list
  python tools/invite_cli.py revoke XXXX-XXXX-XXXX-XXXX
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import auth  # noqa: E402


def _fmt(ts) -> str:
    if not ts:
        return "永久"
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def cmd_new(args) -> None:
    res = auth.create_code(args.label, args.uses, args.days)
    print(f"邀请码：{res['code']}")
    print(f"  备注：{res['label']}　次数：{'不限' if res['max_uses'] == 0 else res['max_uses']}　到期：{_fmt(res['expires'])}")


def cmd_init(args) -> None:
    existing = auth.list_codes()
    if existing:
        print(f"已存在 {len(existing)} 个邀请码，未重复初始化。用 list 查看。")
        return
    print("首次初始化，生成 3 个邀请码（请妥善保存）：\n")
    for i in range(3):
        cmd_new(argparse.Namespace(label=f"初始用户{i + 1}", uses=0, days=None))


def cmd_list(args) -> None:
    codes = auth.list_codes()
    if not codes:
        print("尚无邀请码，运行 init 或 new 生成。")
        return
    print(f"{'ID':<14}{'备注':<16}{'已用':<8}{'到期':<14}{'状态'}")
    for c in codes:
        uses = "不限" if c["max_uses"] == 0 else f"{c['uses']}/{c['max_uses']}"
        status = "已停用" if c["revoked"] else "有效"
        print(f"{c['id']:<14}{c['label'][:14]:<16}{uses:<8}{_fmt(c['expires']):<14}{status}")


def cmd_revoke(args) -> None:
    ok = auth.revoke_code(args.code)
    print("已停用" if ok else "未找到该邀请码")


def main() -> None:
    ap = argparse.ArgumentParser(description="课堂笔记生成器 · 邀请码管理")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("new", help="生成新邀请码")
    p.add_argument("--label", default="", help="使用人备注")
    p.add_argument("--uses", type=int, default=0, help="可用次数，0 表示不限")
    p.add_argument("--days", type=int, default=None, help="有效天数，缺省为永久")
    p.set_defaults(func=cmd_new)

    p = sub.add_parser("init", help="首次初始化 3 个邀请码")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("list", help="列出邀请码")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("revoke", help="停用邀请码")
    p.add_argument("code", help="邀请码或 ID")
    p.set_defaults(func=cmd_revoke)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
