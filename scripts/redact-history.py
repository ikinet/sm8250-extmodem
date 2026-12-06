#!/usr/bin/env python3
"""发布前把历史里的个人信息替换掉（git filter-branch 的 tree/msg 过滤器）。

    git filter-branch -f \\
        --tree-filter "$PWD/scripts/redact-history.py tree" \\
        --msg-filter  "$PWD/scripts/redact-history.py msg" \\
        -- --branches

为什么要有这个文件：脱敏是**改历史**，必须可复现、可 review。第一次做的时候
脚本放在 /tmp，改完就没了，别人无法核对到底替换了什么。

**表里的字符串故意用 `_j()` 拼出来**：这个脚本自己也在被 tree-filter 扫的树里，
直接写字面量的话，跑完就变成 `(b"假值", b"假值")` —— 既看不出替换了什么，也
不能再跑（第一版就是这样自毁的）。拼出来的字符串不构成连续字节，扫不到。

替换表只做精确字节替换，不用正则 —— 正则改历史太容易误伤正文。
加新条目时把「真实值 -> 替换值」和出处一起写清楚。
"""
import sys


def _j(*parts):
    """把片断拼成 bytes，让完整字面量不出现在文件里（防自改）。"""
    return b"".join(p.encode() if isinstance(p, str) else p for p in parts)


REPL = [
    # ---- SIM 标识（docs/STATUS.md 与逐轮记录里的 AT+CIMI / ICCID 输出）----
    (_j("46001", "3916316061"), _j("46000", "0000000000")),
    (_j("89860124", "801207208102"), _j("89860000", "000000000000")),
    (_j("46002", "6124227157"), _j("46000", "0000000000")),
    # ---- 端到端短信时延测试里用的真实号码 ----
    (_j("19533", "778387"), _j("13800", "138000")),
    # 同一个号码在 DELIVER PDU 里的 BCD 编码（11 位 + F 填充）
    (_j("913573", "8783F7"), _j("310810", "8300F0")),
    # ---- mhi_hwip0 的真实 MAC（重新 apply format 前后各一个）----
    (_j("66:93:12", ":ad:f9:27"), _j("02:00:00", ":00:00:01")),
    (_j("a2:94:8a", ":66:c6:55"), _j("02:00:00", ":00:00:01")),
    (_j("02:c3:7c", ":cb:4c:bb"), _j("02:00:00", ":00:00:02")),
]


def redact(data):
    for old, rep in REPL:
        data = data.replace(old, rep)
    return data


def tree_filter():
    import os
    changed = 0
    for root, dirs, files in os.walk("."):
        if ".git" in dirs:
            dirs.remove(".git")
        for name in files:
            path = os.path.join(root, name)
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            new = redact(data)
            if new != data:
                with open(path, "wb") as f:
                    f.write(new)
                changed += 1
    if changed:
        print("redacted %d file(s)" % changed, file=sys.stderr)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "tree"
    if mode == "msg":
        sys.stdout.buffer.write(redact(sys.stdin.buffer.read()))
    else:
        tree_filter()
    return 0


if __name__ == "__main__":
    sys.exit(main())
