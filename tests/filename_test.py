"""Windows 文件名净化与重名去重单测（在任意平台可跑，不依赖 Windows）。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "client"))

from mcr_proto import sanitize_filename, unique_rel_path  # noqa: E402

passed = 0


def check(name, cond, detail=""):
    global passed
    assert cond, f"FAIL {name}: {detail}"
    passed += 1
    print(f"PASS {name}")


def main():
    check("非法字符替换为下划线",
          sanitize_filename('a<b>c:d"e|f?g*h.txt', windows=True) == "a_b_c_d_e_f_g_h.txt",
          sanitize_filename('a<b>c:d"e|f?g*h.txt', windows=True))
    check("斜杠与反斜杠替换",
          sanitize_filename("a/b\\c.txt", windows=True) == "a_b_c.txt",
          sanitize_filename("a/b\\c.txt", windows=True))
    check("控制字符替换",
          sanitize_filename("a\x01b\tc.txt", windows=True) == "a_b_c.txt",
          repr(sanitize_filename("a\x01b\tc.txt", windows=True)))
    check("尾部点与空格去除",
          sanitize_filename("报告 . . ", windows=True) == "报告",
          repr(sanitize_filename("报告 . . ", windows=True)))
    check("纯点号回退为 file",
          sanitize_filename("...", windows=True) == "file" and sanitize_filename("..", windows=True) == "file",
          repr(sanitize_filename("...", windows=True)))
    check("空名回退为 file", sanitize_filename("", windows=True) == "file")
    check("保留设备名加前缀",
          sanitize_filename("CON", windows=True) == "_CON"
          and sanitize_filename("con.txt", windows=True) == "_con.txt"
          and sanitize_filename("COM1", windows=True) == "_COM1"
          and sanitize_filename("LPT9.log", windows=True) == "_LPT9.log",
          [sanitize_filename(x, windows=True) for x in ("CON", "con.txt", "COM1", "LPT9.log")])
    check("非保留名不改动",
          sanitize_filename("COM10", windows=True) == "COM10"
          and sanitize_filename("console.txt", windows=True) == "console.txt")
    long_name = ("长" * 120) + ".txt"
    out = sanitize_filename(long_name, windows=True)
    check("超长文件名截断且保留扩展名",
          len(out.encode("utf-8")) <= 240 and out.endswith(".txt") and len(out) > 10,
          len(out.encode("utf-8")))
    check("非 Windows 模式保留原中文与空格",
          sanitize_filename("普通 文件.txt") == "普通 文件.txt"
          and sanitize_filename("a/b") == "a_b")

    used = set()
    p1 = unique_rel_path(["dir", "报告.txt"], used, case_insensitive=True)
    p2 = unique_rel_path(["dir", "报告.txt"], used, case_insensitive=True)
    p3 = unique_rel_path(["dir", "报告.txt"], used, case_insensitive=True)
    check("同名去重编号", p1 == ["dir", "报告.txt"] and p2 == ["dir", "报告 (2).txt"] and p3 == ["dir", "报告 (3).txt"], [p1, p2, p3])
    p4 = unique_rel_path(["dir", "报告.TXT"], used, case_insensitive=True)
    check("大小写不敏感去重", p4 == ["dir", "报告 (4).TXT"], p4)
    p5 = unique_rel_path(["dir2", "报告.txt"], used, case_insensitive=True)
    check("不同目录同名不冲突", p5 == ["dir2", "报告.txt"], p5)

    print(f"FILENAME TEST PASS ({passed} checks)")


if __name__ == "__main__":
    main()
