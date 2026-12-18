#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 radar 单页中提炼「新闻照妖镜」为独立可部署前端。

用法：python3 tools_extract_mirror.py <源index.html> <输出index.html>
只做删除/替换，不重写样式，保证与线上视觉一致。
"""
import re
import sys
from pathlib import Path


def extract(src_path: str, out_path: str) -> None:
    text = Path(src_path).read_text(encoding="utf-8")

    def cut(start_marker: str, end_marker: str, label: str) -> None:
        nonlocal text
        i = text.find(start_marker)
        if i < 0:
            raise SystemExit(f"[FAIL] 起始标记未找到: {label}")
        j = text.find(end_marker, i)
        if j < 0:
            raise SystemExit(f"[FAIL] 结束标记未找到: {label}")
        j += len(end_marker)
        text = text[:i] + text[j:]
        print(f"[OK] 删除 {label}")

    # 1. CSS：全球资讯入口按钮样式
    cut('/* 全球资讯终端：与 Hero .core-blue',
        '.view-nav .view-tab-main[data-view="finance"].on em{color:rgba(4,18,46,.72);border-left-color:rgba(4,18,46,.28)}',
        'CSS-全球资讯入口')

    # 2. CSS：板块二宽度与终端容器
    cut('/* 板块二与板块一同宽', '.fin-term-hd .fin-live{width:7px;height:7px}', 'CSS-终端容器')

    # 3. CSS：全球资讯平台整段
    cut('/* ===== 第二部分：全球金融资讯聚合平台 ===== */', '.fin-skel{color:#8a95ad;font-size:calc(13px * var(--fs));padding:12px 14px}', 'CSS-全球资讯')

    # 4. CSS：@media 中残留的 fin- 单条规则
    before = text
    text = re.sub(r'^\s*\.fin-[^\n]*\n', '', text, flags=re.M)
    print(f"[OK] 删除移动端 fin- 规则 {len(before) - len(text)} 字符")

    # 5. HTML：Hero 导航里的全球资讯入口
    text = re.sub(r'<a href="#finance"[^>]*>.*?</a>\s*', '', text, count=1)
    print("[OK] 删除 Hero 全球资讯入口")

    # 6. HTML：sticky 导航里的全球资讯入口
    text = re.sub(r'<a class="view-tab view-tab-main" href="#finance"[^>]*>.*?</a>\s*', '', text, count=1)
    print("[OK] 删除 sticky 导航全球资讯入口")

    # 7. HTML：板块二整段
    cut('<section id="finance" data-view="finance">', '</section>', 'HTML-板块二')

    # 8. JS：全球资讯数据脚本整段
    cut('<script>\n/* ===== 第二部分：全球金融资讯聚合平台（实时数据） ===== */', '</script>', 'JS-全球资讯')

    # 9. JS：导航 ids 去掉 finance
    old_ids = "var ids=['news','finance','ladder','more'];"
    if old_ids not in text:
        raise SystemExit("[FAIL] 导航 ids 未找到")
    text = text.replace(old_ids, "var ids=['news','ladder','more'];")
    print("[OK] 导航 ids 去掉 finance")

    # 10. 导航提示文字
    text = text.replace('照妖镜在上 · 资讯在下 · 顺序往下看', '照妖镜在上 · 往下看证据五级')

    # 11. API 地址：同源优先；本地 file: 打开时可直连指定服务器，支持 window.MIRROR_API_BASE 覆盖
    old_api = '''var SAME=/^(localhost|127\\.0\\.0\\.1|yanming\\.site)$/.test(location.hostname||"");
var API_BASE=SAME?"/radar/api":"https://yanming.site/radar/api";
if(!SAME&&!/^file:$|^about:$/.test(location.protocol)||location.protocol==="file:"){'''
    new_api = '''// API 地址：正式部署走同源 /radar/api（nginx 反代到本地 8787）；
// 本地双击打开 HTML 时直连下方 OFFICIAL_API，也可在页面之前设置 window.MIRROR_API_BASE 覆盖。
var OFFICIAL_API="https://yanming.site/radar/api";
var API_BASE=window.MIRROR_API_BASE||(location.protocol==="file:"?OFFICIAL_API:"/radar/api");
var LOCAL_COPY=(location.protocol==="file:"&&!window.MIRROR_API_BASE);
if(LOCAL_COPY){'''
    if old_api not in text:
        raise SystemExit("[FAIL] API_BASE 代码块未找到")
    text = text.replace(old_api, new_api)
    print("[OK] API 地址改为可配置")

    # 12. 离线提示里的正式入口链接文案保留，但改成更中性的说法
    text = text.replace('你打开的是本页的<b>离线副本</b>。一键分析已自动直连正式服务器，功能可用；更稳定的体验请用正式入口',
                        '你打开的是<b>本地副本</b>。一键分析已自动直连诊断服务器，功能可用；部署到自己的域名后会自动改用同源接口。')

    # 13. 页面标题与 Hero 主入口文案调整为独立版
    text = text.replace('<title>新闻速断专家 · 股票新闻研判</title>',
                        '<title>新闻照妖镜 · 股票新闻研判</title>')
    text = text.replace('树帆教研院 · 每日新闻速断', '新闻照妖镜 · 每日研判')
    text = text.replace('<h1 data-page-node-id="esWU0afuyAUENKsf5Zf55K">新闻速断专家</h1>',
                        '<h1>新闻照妖镜</h1>')

    # 14. 板块标题去掉「板块一」前缀（独立包不再有板块二）
    text = text.replace('板块一 · 新闻照妖镜', '新闻照妖镜')

    # 15. 去掉设计工具注入的 data-page-node-id 属性（不影响功能，让源码干净）
    text = re.sub(r'\s+data-page-node-id="[^"]*"', '', text)

    # 残留检查
    leftovers = [k for k in ('id="finance"', 'finQuoteList', 'FIN_API', '/finance/?embed=1') if k in text]
    if leftovers:
        raise SystemExit(f"[FAIL] 仍有全球资讯残留: {leftovers}")

    Path(out_path).write_text(text, encoding="utf-8")
    print(f"[DONE] 输出 {out_path} ({len(text)} 字符)")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("用法: python3 tools_extract_mirror.py <源index.html> <输出index.html>")
    extract(sys.argv[1], sys.argv[2])
