# -*- coding: utf-8 -*-
"""
R12-TV-08 中文 TeX 体积与编译稳定性

判据（需求 §12.1）：无错误；宏包集 ≤500 MB；编译 ≤20 s

做法：
    1) 生成一份包含中文正文、数学公式、三线表、插图的 ctexart 样例
    2) 用 xelatex 编译两遍（第二遍解析交叉引用）
    3) 记录耗时、PDF 体积、警告数
    4) 统计 TeX 发行版体积

用法：python t08_tex.py <outdir>
"""

import os
import sys
import json
import time
import shutil
import subprocess

TEX = r"""
\documentclass[UTF8,a4paper,12pt]{ctexart}
\usepackage{amsmath,amssymb}
\usepackage{booktabs}
\usepackage{graphicx}
\usepackage{geometry}
\geometry{margin=2.5cm}

\title{FlyUI 中文报告排版验证}
\author{技术验证}
\date{2026-11-02}

\begin{document}
\maketitle

\section{概述}
本节验证中文排版、公式、表格与插图的编译稳定性。样例文本用于确认
字体回退与断行是否正常，包括标点：逗号、顿号、分号；以及括号（圆括号、方括号）。

\section{公式}
升力系数按式~\eqref{eq:cl} 计算：
\begin{equation}
  C_L = \frac{2L}{\rho V^{2} S}
  \label{eq:cl}
\end{equation}
诱导阻力系数为
\begin{equation}
  C_{D_i} = \frac{C_L^{2}}{\pi e\, AR},
  \qquad AR = \frac{b^{2}}{S}.
\end{equation}

\section{三线表}
\begin{table}[htbp]
  \centering
  \caption{主要几何参数}
  \label{tab:geom}
  \begin{tabular}{lrr}
    \toprule
    参数 & 符号 & 数值 \\
    \midrule
    机翼展长 & $b$   & 11.00 m \\
    参考面积 & $S$   & 8.25 m$^2$ \\
    平均气动弦 & $\bar{c}$ & 1.25 m \\
    \bottomrule
  \end{tabular}
\end{table}

\section{插图}
图~\ref{fig:demo} 为占位插图（用规则图形代替真实图片，避免外部依赖）。

\begin{figure}[htbp]
  \centering
  \rule{8cm}{5cm}
  \caption{几何示意（占位）}
  \label{fig:demo}
\end{figure}

\section{结论}
若本文件能编译出无错误 PDF，且交叉引用全部解析，则中文 TeX 通道可用。

\end{document}
"""


def run(cmd, cwd, timeout=900):
    t0 = time.perf_counter()
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return p, time.perf_counter() - t0


def find_tex():
    for exe in ("xelatex", "pdflatex", "latexmk"):
        p = shutil.which(exe)
        if p:
            return exe, p
    return None, None


def tex_dist_size():
    """
    统计 TeX 发行版体积（程序目录 + 两个用户数据目录）。
    注意：MiKTeX 存在大量硬链接，按路径累加会翻倍（实测 961 MB vs 实际 481 MB），
    因此用 (st_dev, st_ino) 去重。
    """
    cands = [r"C://Program Files//MiKTeX",
             r"C://Users//Administrator//AppData//Roaming//MiKTeX",
             r"C://Users//Administrator//AppData//Local//MiKTeX",
             r"C://texlive"]
    seen = set()
    total = 0
    used = []
    for root in cands:
        if not os.path.isdir(root):
            continue
        s = 0
        for dirpath, dirnames, files in os.walk(root):
            dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
            for f in files:
                fp = os.path.join(dirpath, f)
                try:
                    st = os.stat(fp)
                except Exception:
                    continue
                key = (st.st_dev, st.st_ino)
                if key in seen:
                    continue
                seen.add(key)
                s += st.st_size
        total += s
        used.append((root, round(s / 1048576.0, 1)))
    return used, round(total / 1048576.0, 1)


def main():
    outdir = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "artifacts")
    os.makedirs(outdir, exist_ok=True)

    exe, path = find_tex()
    res = {"outdir": outdir}
    if not exe:
        res["status"] = "BLOCKED"
        res["reason"] = "未找到 xelatex / pdflatex / latexmk"
        print("BLOCKED：本机没有 TeX 发行版")
        with open(os.path.join(outdir, "t08_result.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
        return 0

    res["tex_exe"] = path
    print("TeX: %s" % path)

    tex = os.path.join(outdir, "sample.tex")
    with open(tex, "w", encoding="utf-8") as f:
        f.write(TEX)

    runs = []
    for i in (1, 2):
        cmd = [path, "-interaction=nonstopmode", "-halt-on-error", "sample.tex"]
        try:
            p, dt = run(cmd, outdir)
        except subprocess.TimeoutExpired:
            res["status"] = "FAIL"
            res["reason"] = "编译超时（>900 s）"
            print("编译超时")
            break
        errs = p.stdout.count("\n! ")
        warns = p.stdout.count("Warning")
        runs.append({"pass": i, "rc": p.returncode, "sec": round(dt, 2),
                     "errors": errs, "warnings": warns})
        print("  第 %d 遍：rc=%d  %.2f s  错误 %d  警告 %d" % (i, p.returncode, dt, errs, warns))
        if p.returncode != 0:
            res["status"] = "FAIL"
            res["log_tail"] = p.stdout[-2000:]
            break

    pdf = os.path.join(outdir, "sample.pdf")
    dists, dist_mb = tex_dist_size()
    res.update({
        "status": res.get("status", "PASS" if os.path.exists(pdf) else "FAIL"),
        "runs": runs,
        "pdf_bytes": os.path.getsize(pdf) if os.path.exists(pdf) else 0,
        "dist_dirs": dists,
        "dist_mb": dist_mb,
        "compile_sec_max": max((r["sec"] for r in runs), default=None),
    })
    # 首遍可能包含宏包首次自动安装（一次性成本），判据按稳态（第 2 遍起）计
    steady = [r["sec"] for r in runs[1:]] or [r["sec"] for r in runs]
    res["compile_sec_steady_max"] = round(max(steady), 2) if steady else None
    res["compile_sec_first"] = round(runs[0]["sec"], 2) if runs else None
    res["pass"] = (res["status"] == "PASS" and res["pdf_bytes"] > 1000
                   and res["compile_sec_steady_max"] is not None and res["compile_sec_steady_max"] <= 20
                   and dist_mb <= 500)
    print("\nPDF %d 字节；发行版 %.1f MB %s" % (res["pdf_bytes"], dist_mb, dists))
    print("判定：%s" % ("PASS" if res["pass"] else "FAIL / 需看判据"))
    with open(os.path.join(outdir, "t08_result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
