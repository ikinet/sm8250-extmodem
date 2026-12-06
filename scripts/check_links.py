#!/usr/bin/env python3
"""检查 markdown 里的相对链接指向的文件真的存在。

只查本仓内的相对路径；http(s)、mailto、页内锚点跳过。
"""
import os
import re
import subprocess
import sys

LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def md_files():
    out = subprocess.run(["git", "ls-files", "*.md"], capture_output=True, text=True)
    return [line for line in out.stdout.splitlines() if line]


def check(paths):
    bad = []
    for path in paths:
        base = os.path.dirname(path)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        in_fence = False
        for lineno, line in enumerate(text.splitlines(), 1):
            # 代码块和行内代码里的 []() 是正则/日志，不是链接。
            if line.lstrip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            line = re.sub(r"`[^`]*`", "", line)
            for m in LINK.finditer(line):
                target = m.group(1)
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                # 指向兄弟仓库（../lmi-bringup 之类）的链接：单独 clone 时不存在，
                # 它是跨仓约定，不是本仓的断链。
                if target.startswith("../"):
                    continue
                target = target.split("#", 1)[0]
                if not target:
                    continue
                resolved = os.path.normpath(os.path.join(base, target))
                if not os.path.exists(resolved):
                    bad.append("%s:%d  ->  %s" % (path, lineno, target))
    return bad


def main():
    bad = check(md_files())
    if bad:
        for b in bad:
            print("  " + b, file=sys.stderr)
        return 1
    print("check-links: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
