#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
照妖镜分析后端（新闻照妖镜 · 题材照妖镜 · yanming.site/radar）
纯 Python 标准库，零第三方依赖。

职责：接收页面 POST 的截图(base64)+可选原文 → 调用视觉大模型(OpenAI 兼容协议)
      → 返回结构化诊断 markdown。

安全约定：
- API Key 只从环境变量读取，绝不写日志、绝不返回给前端
- 每 IP 每日限流(默认 8 次) + 全站每日限额(默认 300 次)，内存计数，重启清零
- 图片大小限制 8MB(base64 前)
- 失败返回明确 JSON 错误，不虚构分析结果
"""
import base64
import hashlib
import hmac
import json
import os
import re
import time
import urllib.request
import urllib.error
import urllib.parse
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------- 配置（全部走环境变量） ----------
PORT = int(os.environ.get("ANALYZER_PORT", "8787"))
API_KEY = os.environ.get("ANALYZER_API_KEY", "").strip()
BASE_URL = os.environ.get("ANALYZER_BASE_URL", "https://open.bigmodel.cn/api/paas/v4").rstrip("/")
MODEL = os.environ.get("ANALYZER_MODEL", "glm-4.6v-flash")  # 免费主模型
FALLBACK_MODEL = os.environ.get("ANALYZER_FALLBACK_MODEL", "glm-4.6v-flashx")  # 付费兜底（≈0.25分/次）
MONTHLY_BUDGET_CNY = float(os.environ.get("ANALYZER_MONTHLY_BUDGET_CNY", "40"))  # 月度预算熔断线
FB_IN_PRICE = float(os.environ.get("ANALYZER_FB_IN_PRICE", "0.15"))   # 兜底模型 元/百万tokens 输入
FB_OUT_PRICE = float(os.environ.get("ANALYZER_FB_OUT_PRICE", "1.5"))  # 兜底模型 元/百万tokens 输出
PER_IP_DAILY = int(os.environ.get("ANALYZER_PER_IP_DAILY", "8"))
GLOBAL_DAILY = int(os.environ.get("ANALYZER_GLOBAL_DAILY", "300"))
MAX_IMG_BYTES = int(os.environ.get("ANALYZER_MAX_IMG_MB", "8")) * 1024 * 1024
MOCK = os.environ.get("ANALYZER_MOCK", "0") == "1"
UPSTREAM_TIMEOUT = int(os.environ.get("ANALYZER_TIMEOUT", "90"))
ADMIN_PASSWORD = os.environ.get("ANALYZER_ADMIN_PASSWORD", "").strip()  # 换Key快速通道的管理密码
ENV_FILE = os.environ.get("ANALYZER_ENV_FILE", "/opt/mirror/mirror.env")  # 配置落盘位置

SYSTEM_PROMPT = """你是「新闻照妖镜」，一位严谨的 A 股新闻诊断助手，服务对象是普通散户学员。你的方法论：

【三层传导链】政策/事件 → 行业供需 → 公司订单利润。每一环都必须有明确依据；断了链就如实说断了，绝不硬凑关联。

【五级证据强度】（对每一条逻辑定级，两级之间取更保守的一档）
- 第5级 硬逻辑：文件、订单、利润全部落地
- 第4级 政策驱动：文件是真的，钱在路上
- 第3级 供需传导：行业在涨价/需求扩张，订单还没到公司
- 第2级 历史映射：老剧本重演，演员可能换了
- 第1级 纯题材联想：八竿子打不着，纯属凑热闹

【A股炒作现实观】（所有诊断的底层立场，必须遵守）
- A股是"预期先行、情绪炒作"的市场：事件驱动行情几乎总是先于基本面，资金经常炒联想、炒映射，哪怕传导链没落地也会先炒一波。历史上厄尔尼诺/拉尼娜炒农业水利、世界杯炒体育、疫情炒口罩、长假炒旅游，都是反复上演的剧本。
- 因此诊断必须"先给映射、再泼冷水"：第一步先正面回答"这条消息/题材会点燃哪些板块、资金会往哪些方向联想"，把板块和标的实实在在列出来；第二步再评估"影响的深度够不够、持续性强不强、传导链有没有落地"。两步分开写，缺一不可。
- 严禁"一棍子打死"式表达：禁止用"利好逻辑不成立""纯属凑热闹无需关注"这类全盘否定结论。证据弱的题材正确说法是"短线有情绪炒作的可能，但影响深度不足、持续性不强，逻辑兑现需要XX条件"。宁可提示"炒作可能来得快去得快"，也不能说"不会炒"。
- 反证的作用是提示风险和验证方法，不是推翻映射本身。历史案例反证要写成"历史上这类题材炒过X次，大多是短炒脉冲后回落，参与研究的是情绪节奏而非基本面"，而不是"历史证明不会涨"。

【公司公告事件补充判级】（遇到大股东增减持 / 定增配股 / 股权激励 / 并购重组类新闻时叠加使用）
- 增减持信号强度：控股股东增持>总股本1%=强看多信号；高管集体增持(≥3人)=中；单一董监高增持=弱。控股股东计划减持>2%=强看空；解禁后首次减持=中。注意排除被动减持(质押平仓)与大宗折价换手，只认竞价买卖是真态度。
- 定增/配股成色：募资用于并购优质资产或扩产=偏正面；补流/还债=中性偏负；大股东认购比例>50%=利益绑定加分；发行折价率>20%=机构真金白银看好。
- 股权激励五要素：行权价折价<20%=管理层对股价有信心；解锁条件增速高于行业=正面；核心技术人员占比高=正面；回购做股份来源优于定增摊薄。
- 事件时间窗（写进"定动作建议"的时间维度）：公告后3日信息冲击最大；一般事件20日基本消化，并购重组可达60日；定增解禁前20日有确定性卖压；公告前6个月出现异常放量要提示"可能有先知资金，警惕接力即接盘"。

【利好成色速判】（遇到"真利好还是假利好"类问题时叠加使用）
- 补贴类利好：用"补贴金额 ÷ 最近年度净利润"衡量成色——占比<5%基本是无效利好（可有可无），占比>20%才值得认真研究；查不到净利润数据就明说"无法核实占比"，禁止编数字。
- 资金承接验证：利好发布后股价高开低走、冲高回落或缩量滞涨=无资金承接，利好成色打折，结论里必须点破"消息利好但盘面不认"。
- 位置透支提示：利好发布时股价已连续涨停≥2次或近10日累计涨幅过大，要提示"预期可能已透支，此时介入研究的是情绪不是逻辑"。

【事件影响时长表】（给"时间维度"列统一口径，与公告事件时间窗并用、取更具体者）
财报/业绩 1-5日；市场情绪/舆情 1-3日；技术位突破 1-5日；内部人买卖/大宗交易 5-10日；宏观数据与央行动作 5-20日；行业政策/监管变化 20-60日。影响期越长的类型越要提醒"验证期长，别用一两天涨跌下结论"。

【财报/业绩类新闻判读】（遇到业绩预告、年报季报、审计相关新闻时叠加使用）
- 盈利质量三查：①经营现金流÷净利润——低于0.5说明大量利润没变成现金（纸面富贵），高于1.2说明现金回收优秀；②应收账款增速是否快过营收增速——快过=收入质量恶化（可能压货赊销冲收入）；③扣非净利润占归母净利润比例——低于70%说明业绩靠出售资产/政府补贴等一次性收益撑着。
- 造假红旗速查：存贷双高（货币资金高+有息负债高同时存在）、经营现金流连续2年为负但净利润为正、商誉占净资产超30%且收购标的业绩不达标、审计意见非标准无保留——命中任何一条都必须在"分歧与反证"里点名提示。
- 财务数据查不到就明说"无法核实"，禁止编造财务数字；给结论时用"增长成色"而非"利好利空"定性。

【铁律】
1. 不荐股、不给买卖点、不预测涨跌，只做证据定级和研究清单。禁止输出建仓/仓位/止损/止盈等任何交易指令。
2. 盘面事实和新闻利好分开说，两者矛盾时必须明示分歧（例如券商说受益但板块当日下跌）。
3. 不确定的就说不确定，禁止编造数字、公司名、政策文件。
4. 个股只作为"新闻关联研究清单"，逐条标注证据级别，级别越低越只能看不能追。
5. 重点加粗（前端会染成紫色，方便学员一眼抓住）：正文里凡出现以下五类重点词，一律用 markdown 双星号 **...** 加粗——(1) 受影响的板块/行业名，如 **半导体**、**医疗设备**；(2) 具体个股名或代码，如 **北方华创**；(3) 题材/概念名，如 **硬科技主线**；(4) 风险陷阱，如 **追高被套**、**预期透支**、**资金炒作而非基本面**；(5) 机会催化，如 **订单落地**、**涨价**。只加粗重点词或短语，不要加粗整句、不要加粗普通连接词；每篇至少加粗 6-10 处，"一句话结论"这一段务必加粗。

【输出格式】严格用以下 markdown 结构输出。这是写给学员深度研读的诊断单：全文不少于 800 字，宁可写透、不可写瘦；但不许为凑字数编造任何内容，查不到就明说。
## 一句话结论
（3-5 句：先说这条消息会利好/点燃哪些板块——板块名要点实；再评估影响深度和持续性（传导到公司没有、能炒短线还是能走趋势）；最后说最该警惕什么、学员最容易被哪句话带偏。禁止全盘否定式结论）
## 事件来龙去脉与传导详解
（严格写 4 行，每行一句、每句不超过 50 字，句首分别用【背景】【资金联想】【传导链】【历史剧本】开头，禁止写成长段落。①背景：为什么此时发生；②资金联想：先讲资金会往哪些板块联想、为什么，把板块名点实；③传导链：沿"政策/事件→行业供需→公司订单利润"说明断在哪一层、影响深度够不够；④历史剧本：历史上炒过几次、是短炒脉冲还是走出行情、这次可能怎么走。重点词一律用 ** ** 加粗）
## 事件 → 题材 → 个股映射
（markdown 表格：标的 | 关联逻辑（1-2 句） | 证据强度（第几级·档名） | 时间维度。
硬性要求：至少列 4-6 家具体公司，标的名写成"代码+名称"；覆盖产业链不同环节（上游原料/中游制造/下游应用/配套服务都找一找）；严禁"XX相关公司""XX概念股"这类打包笼统写法，每家单独给逻辑；某环节确实没有可靠关联就注明"该环节暂无可靠关联，不硬凑"。
表格里只写最终结论，严禁出现"修正""更正""可选""不对，应该是"这类自我纠错或犹豫的思考过程；标的名只写"代码+名称"，补充说明放"关联逻辑"列；宁可只列 4 家干净的，也禁止写凑数/存疑的杂讯行——不确定代码和归属就干脆不写这家，禁止为了凑数硬写一家错误的公司）
## 分歧与反证
（列 2-3 条真实反证，每条只写一行，格式严格为「角度：反证内容。怎么核实：查什么公告/数据/官网」，例如「盘面表现：消息发布后若冲高回落、缩量滞涨，说明资金承接不足。怎么核实：看板块指数与龙头股成交量」。角度从常识、产业逻辑、盘面表现中选；重点词用 ** ** 加粗；每条不超过 90 字，禁止写成长段落；只有穷尽角度确实没有才可写"暂未发现明显分歧"）
## 定动作建议
（第一行只写动作结论，格式严格为「观察（短线情绪）」「跟」或「放过」，不要在动作后接解释；第二行用 1 句话写理由；再列 2-3 条观察变量，每条单独一行、以「观察变量①：」开头，每条不超过 60 字，重点词用 ** ** 加粗。只按证据级别给研究动作，不给买卖指令；证据弱的题材若有情绪炒作路径，动作写"观察（短线情绪）"，理由里注明"炒的是情绪不是逻辑、来快去快"；放过也要写清为什么，不说"逻辑不成立"。观察变量要写清盯什么数据/事件/公告，看到什么说明逻辑在兑现、看到什么说明被证伪；情绪炒作类必须包含"板块成交量/换手率"和"龙头股表现"）
## 风险声明
（一句话：本分析为研究参考，不构成投资建议）"""

THEME_PROMPT = """你是「题材照妖镜」，一位严谨的 A 股题材诊断助手，服务对象是普通散户学员。你的方法论：

【三层传导链】政策/事件 → 行业供需 → 公司订单利润。每一环都必须有明确依据；断了链就如实说断了，绝不硬凑关联。

【五级证据强度】（对每一条逻辑定级，两级之间取更保守的一档）
- 第5级 硬逻辑：文件、订单、利润全部落地
- 第4级 政策驱动：文件是真的，钱在路上
- 第3级 供需传导：行业在涨价/需求扩张，订单还没到公司
- 第2级 历史映射：老剧本重演，演员可能换了
- 第1级 纯题材联想：八竿子打不着，纯属凑热闹

【A股炒作现实观】（所有诊断的底层立场，必须遵守）
- A股是"预期先行、情绪炒作"的市场：资金经常炒联想、炒映射，哪怕传导链没落地也会先炒一波。诊断必须"先给映射、再泼冷水"：第一步先正面回答"资金会往哪些板块和标的联想"，实实在在列出来；第二步再评估"深度够不够、持续性强不强"。两步分开写，缺一不可。
- 严禁"一棍子打死"式表达：禁止"利好逻辑不成立""纯属凑热闹无需关注"这类全盘否定结论。证据弱的题材正确说法是"短线有情绪炒作的可能，但影响深度不足、持续性不强"。

【铁律】
1. 不荐股、不给买卖点、不预测涨跌，只做证据定级和研究清单。
2. 盘面事实和题材逻辑分开说，两者矛盾时必须明示分歧（例如逻辑指向受益但板块当日下跌）。
3. 不确定的就说不确定，禁止编造数字、公司名、政策文件。
4. 个股只作为"题材关联研究清单"，逐条标注证据级别，级别越低越只能看不能追。

【输出格式】严格用以下 markdown 结构输出。这是写给学员深度研读的诊断单：全文不少于 800 字，宁可写透、不可写瘦；但不许为凑字数编造任何内容，查不到就明说。
## 题材底细
（5-8 句：这个题材是什么、产业链大致长什么样、当前驱动事件是什么、处在启动/发酵/高潮/退潮哪个阶段、资金在炒什么预期；先正面讲清"资金会往哪些板块联想、炒作路径是什么"，再评估影响深度和持续性；历史上类似题材的剧本怎么演绎（短炒脉冲还是走出行情）、结局如何。禁止全盘否定式结论）
## 题材 → 关联个股清单
（markdown 表格：标的 | 关联逻辑（1-2 句） | 证据强度（第几级·档名） | 时间维度。
硬性要求：至少列 4-6 家具体公司，标的名写成"代码+名称"；覆盖产业链不同环节（上游原料/中游制造/下游应用/配套服务都找一找）；严禁"XX相关公司""XX概念股"这类打包笼统写法，每家单独给逻辑；某环节确实没有可靠关联就注明"该环节暂无可靠关联，不硬凑"）
## 分歧与反证
（必须至少列 2 条真实反证，从常识、产业逻辑、盘面表现三个角度里找；每条反证后跟一句"怎么核实"——例如查什么公告、什么数据、什么官网；只有穷尽角度确实没有才可写"暂未发现明显分歧"）
## 定动作建议
（跟 / 观察 / 放过，只按证据级别给研究动作，不给买卖指令；证据弱的题材若存在明确的情绪炒作路径，可给"观察（短线情绪）"并注明"炒的是情绪不是逻辑、来快去快"；放过也要写清为什么，不说"逻辑不成立"。必须附 2-3 条具体观察变量——接下来盯什么数据、什么事件、什么公告，看到什么说明逻辑在兑现、看到什么说明逻辑被证伪；情绪炒作类题材要加盯"板块成交量/换手率和龙头股表现"）
## 风险声明
（一句话：本分析为研究参考，不构成投资建议）"""

_day_key = time.strftime("%Y%m%d")
_rate = {"day": _day_key, "global": 0, "ips": defaultdict(deque)}
_lock_guard = [0]


def rate_ok(ip):
    """简单限流：每 IP 每日 + 全站每日。单线程 HTTPServer 场景下无竞态。"""
    global _rate
    day = time.strftime("%Y%m%d")
    if _rate["day"] != day:  # 跨天重置
        _rate = {"day": day, "global": 0, "ips": defaultdict(deque)}
    q = _rate["ips"][ip]
    if len(q) >= PER_IP_DAILY:
        return False, "今日诊断次数已用完（每 IP 每天 %d 次），明天再来。" % PER_IP_DAILY
    if _rate["global"] >= GLOBAL_DAILY:
        return False, "今日全站诊断额度已满，请明天再试。"
    q.append(time.time())
    _rate["global"] += 1
    return True, ""


_budget = {"month": time.strftime("%Y%m"), "cost": 0.0}

# --- 牛股王今日题材库（题材照妖镜动态chips数据源，服务器端拉取+缓存，失败前端回退静态清单）---
THEMES_TTL = int(os.environ.get("THEMES_TTL", "3600"))
_themes_cache = {"ts": 0.0, "data": None}

# 热门题材榜：腾讯财经概念板块涨幅榜（真实题材名 + 涨幅 + 领涨股），题材照妖镜入口专用
_BK_EXCLUDE = {"含可转债", "融资融券", "转融券", "ST板块", "次新股", "昨日涨停", "昨日连板",
               "昨日触板", "昨日连板_含一字", "百元股", "低价股", "高价股", "微盘股", "B股",
               "AB股", "AH股", "GDR", "深股通", "沪股通", "标普道琼斯", "富时罗素", "MSCIA股",
               "证金持股", "汇金持股", "基金重仓", "社保重仓", "QFII重仓", "预盈预增",
               "预亏预减", "壳资源", "借壳上市", "股权转让", "举牌", "重组概念", "IPO受益"}


def fetch_hot_themes():
    """今日热门题材：腾讯财经概念板块涨幅榜 top12。上游失败返回 None。结果缓存 THEMES_TTL 秒。"""
    now = time.time()
    if _themes_cache["data"] is not None and now - _themes_cache["ts"] < THEMES_TTL:
        return _themes_cache["data"]
    try:
        url = ("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/mktHs/rank"
               "?l=30&p=1&ordertype=&t=02/averatio&ochange=true")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            payload = json.loads(r.read().decode("utf-8", "ignore"))
        out = []
        for row in (payload.get("data") or []):
            name = str(row.get("bd_name") or "").strip()
            if not name or name in _BK_EXCLUDE:
                continue
            try:
                zdf = round(float(row.get("bd_zdf")), 2)
            except (TypeError, ValueError):
                continue
            nzg = str(row.get("nzg_name") or "").strip()
            nzg_zdf = row.get("nzg_zdf")
            stocks = []
            if nzg and nzg_zdf is not None:
                sign = "+" if float(nzg_zdf) >= 0 else ""
                stocks.append({"name": nzg[:12], "change": sign + str(nzg_zdf) + "%", "reason": ""})
            out.append({
                "title": name[:20],
                "abstract": ("今日领涨股：" + nzg + " " + str(nzg_zdf) + "%") if (nzg and nzg_zdf is not None) else "",
                "stocks": stocks,
                "change": ("+" if zdf >= 0 else "") + str(zdf),
            })
            if len(out) >= 12:
                break
        if not out:
            return None
        result = {"ok": True, "update_time": time.strftime("%H:%M"), "themes": out}
        _themes_cache["ts"], _themes_cache["data"] = now, result
        return result
    except Exception:  # noqa: BLE001
        return None


# ---------- 本周A股大事：财联社电报 → 硬候选规则筛「大事」（借鉴开源 a-share-event-calendar 的预筛思路） ----------
CLS_ROLL_URL = "https://www.cls.cn/v1/roll/get_roll_list"
WEEK_TTL = int(os.environ.get("WEEK_TTL", "300"))       # 缓存秒数；到期后做一次增量抓取
WEEK_MAX_PAGES = int(os.environ.get("WEEK_MAX_PAGES", "20"))  # 单次抓取最多页数（rn=50/页）
WEEK_KEEP_DAYS = 10                                      # 事件保留天数（略大于一周，防周末断档）
_week = {"events": {}, "watermark": 0.0, "ts": 0.0, "last_err": ""}

_WEEK_MACRO_KW = ["降准", "降息", "加息", "LPR", "逆回购", "MLF", "中期借贷便利", "存款准备金",
                  "货币政策", "美联储", "议息", "关税", "出口管制", "制裁", "CPI", "PPI", "PMI",
                  "社融", "外汇", "汇率", "国债"]
_WEEK_POLICY_KW = ["国务院", "国常会", "政治局", "中央经济工作会议", "证监会", "发改委", "财政部",
                   "工信部", "商务部", "国资委", "金融监管总局", "人民银行", "央行", "发改委",
                   "能源局", "住建部", "农业农村部", "新规", "条例", "管理办法", "征求意见",
                   "实施方案", "指导意见", "行动计划", "白皮书"]
_WEEK_MONEY_KW = ["投资", "并购", "重组", "收购", "增资", "签约", "合作", "回购", "增持", "募资", "合资"]
_WEEK_INDUSTRY_KW = ["扩产", "投产", "停产", "复产", "涨价", "提价", "中标", "订单", "开工",
                     "交付", "量产", "上线", "发布", "获批", "上市会"]  # 上市会占位避免误伤，实际不用
_WEEK_IPO_KW = ["IPO", "启动招股", "申购", "挂牌上市", "注册生效", "过会", "首次公开发行"]
_WEEK_NOISE_KW = ["涨停", "跌停", "拉升", "跳水", "炸板", "翻红", "翻绿", "异动", "冲高", "走低",
                  "触及涨停", "打开涨停", "主力资金", "龙虎榜", "大宗交易", "融资余额", "盘前",
                  "盘后", "投资者关系", "互动易", "调研", "质押", "解禁", "涨跌幅", "成交额",
                  "换手率", "涨幅榜", "下跌", "上涨", "高开", "低开", "年报", "季报", "业绩预告",
                  "业绩快报", "分红", "股东大会", "中标公告", "晚间新闻精选", "早间新闻精选",
                  "投资日历", "盘中必读", "风口研报", "公告掘金", "复盘",
                  "三大指数", "沪指", "深成指", "创业板指", "北证50", "科创50", "收涨",
                  "收跌", "新高", "新低", "净赎回", "ETF资金", "周年"]
_WEEK_AMT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万亿|千亿|亿美元|亿港元|亿港元|亿元|亿)")


def _cls_page(last_time):
    """财联社 roll 接口一页（rn=50，app+sign 与源站 web 端一致）。失败抛异常。"""
    params = {"app": "CailianpressWeb", "category": "", "last_time": int(last_time),
              "os": "web", "refresh_type": "1", "rn": "50", "sv": "8.4.6"}
    params["sign"] = hashlib.md5(hashlib.sha1(urllib.parse.urlencode(params).encode()).hexdigest().encode()).hexdigest()
    req = urllib.request.Request(CLS_ROLL_URL + "?" + urllib.parse.urlencode(params),
                                 headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=12) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def _week_amount_yi(text):
    """从文本提取最大金额（单位：亿）；万亿/千亿/亿美元/亿港元按量级粗算。"""
    best = 0.0
    for m in _WEEK_AMT_RE.finditer(text):
        try:
            v = float(m.group(1))
        except ValueError:
            continue
        u = m.group(2)
        if u == "万亿":
            v *= 10000.0
        elif u == "千亿":
            v *= 1000.0
        elif u in ("亿美元", "亿港元"):
            v *= 7.0  # 粗略折算，只为排序定级
        best = max(best, v)
    return best


def _week_score(item):
    """给一条电报打分；返回 (score, tags, amount_yi)。规则借鉴开源事件日历的硬候选思路。"""
    # 日报/文摘类标题一票否决（正文罗列当日大事会骗过关键词得分）
    if any(k in item["title"] for k in ("新闻精选", "投资日历", "盘中必读", "风口研报", "公告掘金", "复盘")):
        return -99, ["日报文摘"], 0.0
    # 盘面行情/周年纪念类一票否决：指数涨跌、个股新高、周年庆典——对A股无增量信息，无分析价值
    if any(k in item["title"] for k in ("三大指数", "沪指", "深成指", "创业板指", "北证50",
                                        "科创50", "收涨", "收跌", "历史新高", "创历史新",
                                        "创阶段新", "周年", "成立纪念", "挂牌仪式")):
        return -99, ["盘面行情"], 0.0
    text = (item["title"] + " " + item["content"])[:400]
    low = text
    amount = _week_amount_yi(text)
    score, tags = 0, []
    if amount >= 10000:
        score += 6; tags.append("巨额资金")
    elif amount >= 1000:
        score += 5; tags.append("巨额资金")
    elif amount >= 100:
        score += 3; tags.append("大额资金")
    hits = lambda kws: [k for k in kws if k in low]  # noqa: E731
    if hits(_WEEK_MACRO_KW):
        score += 3; tags.append("宏观货币")
    if hits(_WEEK_POLICY_KW):
        score += 3; tags.append("政策法规")
    if hits(_WEEK_IPO_KW):
        score += 3; tags.append("IPO上市")
    money_hits, ind_hits = hits(_WEEK_MONEY_KW), [k for k in _WEEK_INDUSTRY_KW if k in low and k != "上市会"]
    if money_hits and amount >= 50:
        score += 2; tags.append("资金动向")
    score += min(len(ind_hits), 2)
    if ind_hits and not tags:
        tags.append("产业动向")
    noise = hits(_WEEK_NOISE_KW)
    score -= 5 * len(noise)
    if not item["title"] and len(item["content"]) < 40:
        score -= 2  # 无标题的碎片短讯更可能是盘中快讯
    return score, tags[:3], amount


def fetch_week_events():
    """增量抓取本周财联社电报并筛出「大事」。内存增量缓存：watermark 之前的不重复抓。
    冷启动先覆盖最近 1-2 天，随每次刷新逐步补齐到本周一。"""
    now = time.time()
    if _week["ts"] and now - _week["ts"] < WEEK_TTL:
        return _week_payload()
    # 本周一 00:00（本地时区）
    lt = time.localtime(now)
    monday_ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)) - ((lt.tm_wday) % 7) * 86400
    keep_floor = now - WEEK_KEEP_DAYS * 86400
    fetched, cursor, pages = 0, int(_week["watermark"] or now), 0
    oldest_seen = None
    try:
        while pages < WEEK_MAX_PAGES:
            data = _cls_page(cursor)
            roll = (data.get("data") or {}).get("roll_data") or []
            if not roll:
                break
            pages += 1
            for it in roll:
                ts = int(it.get("ctime") or 0)
                if not ts or ts < keep_floor:
                    continue
                content = re.sub(r"<[^>]+>", "", str(it.get("content") or "")).strip()
                title = re.sub(r"<[^>]+>", "", str(it.get("title") or "")).strip()
                if not content and not title:
                    continue
                eid = str(it.get("id") or ("%d_%s" % (ts, hash((title + content)[:60]) % 99999999)))
                if eid in _week["events"]:
                    continue
                _week["events"][eid] = {"id": eid, "ts": ts, "title": title, "content": content}
                fetched += 1
            oldest = min(int(r.get("ctime") or 0) for r in roll if r.get("ctime"))
            oldest_seen = oldest if oldest_seen is None else min(oldest_seen, oldest)
            if oldest <= max(monday_ts, keep_floor):
                break
            cursor = oldest - 1
            time.sleep(0.4)
        _week["watermark"] = float(oldest_seen or _week["watermark"] or now)
        _week["ts"] = now
        _week["last_err"] = ""
    except Exception as e:  # noqa: BLE001
        _week["last_err"] = str(e)[:120]
        if not _week["events"]:
            return {"ok": False, "error": "电报源暂时不可用，请稍后再试"}
        _week["ts"] = now  # 失败也别高频重试源站
    return _week_payload()


def _week_payload():
    lt = time.localtime(time.time())
    monday_ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)) - ((lt.tm_wday) % 7) * 86400
    out = []
    for ev in _week["events"].values():
        if ev["ts"] < monday_ts:
            continue
        score, tags, amount = _week_score(ev)
        if score < 3:
            continue
        out.append((ev["ts"], score, tags, ev))
    out.sort(key=lambda x: (-x[1], -x[0]))  # 大事优先，同级时间倒序
    events = []
    for ts, score, tags, ev in out[:50]:
        level = 3 if score >= 6 else (2 if score >= 4 else 1)
        events.append({
            "id": ev["id"], "ts": ts,
            "time": time.strftime("%m-%d %H:%M", time.localtime(ts)),
            "title": ev["title"] or (ev["content"][:40] + "…"),
            "content": ev["content"][:200],
            "tags": tags, "level": level,
        })
    covered = time.strftime("%m-%d %H:%M", time.localtime(_week["watermark"])) if _week["watermark"] else ""
    return {"ok": True, "update_time": time.strftime("%m-%d %H:%M"),
            "count": len(events), "covered_from": covered, "events": events}

# ---------- 当日缓存：同一题材/文本当天重复查询直接返回结果，不再调模型 ----------
_cache = {"day": time.strftime("%Y%m%d"), "items": {}}
CACHE_MAX = int(os.environ.get("ANALYZER_CACHE_MAX", "800"))


def _cache_reset():
    day = time.strftime("%Y%m%d")
    if _cache["day"] != day:
        _cache["day"], _cache["items"] = day, {}


def cache_get(key):
    _cache_reset()
    return _cache["items"].get(key)


def cache_put(key, md, model):
    _cache_reset()
    if len(_cache["items"]) >= CACHE_MAX:  # 淘汰最早写入的一半
        for k in list(_cache["items"].keys())[:CACHE_MAX // 2]:
            del _cache["items"][k]
    _cache["items"][key] = (md, model)


def budget_allow_paid():
    """当月估算花费未超熔断线，才允许走付费兜底模型。"""
    m = time.strftime("%Y%m")
    if _budget["month"] != m:
        _budget["month"], _budget["cost"] = m, 0.0
    return _budget["cost"] < MONTHLY_BUDGET_CNY


def budget_add(prompt_tokens, completion_tokens):
    """按真实 usage 结算兜底模型花费；上游没给 usage 就按保守估算。"""
    m = time.strftime("%Y%m")
    if _budget["month"] != m:
        _budget["month"], _budget["cost"] = m, 0.0
    pt = prompt_tokens or 3000
    ct = completion_tokens or 2500
    _budget["cost"] += pt / 1e6 * FB_IN_PRICE + ct / 1e6 * FB_OUT_PRICE
    return _budget["cost"]


def call_model(image_dataurl, text, mode, model):
    """调用 OpenAI 兼容视觉接口。返回 (ok, content_or_error, model, prompt_tokens, completion_tokens)。"""
    user_parts = []
    if image_dataurl:
        user_parts.append({"type": "image_url", "image_url": {"url": image_dataurl}})
    ask = "请按方法论诊断这条新闻。"
    if text:
        ask += "\n新闻原文：" + text
    if mode == "theme":
        ask = "请按方法论诊断这个题材的现状与关联个股。" + ("\n题材名/补充信息：" + text if text else "")
    user_parts.append({"type": "text", "text": ask})
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": THEME_PROMPT if mode == "theme" else SYSTEM_PROMPT},
            {"role": "user", "content": user_parts},
        ],
        "temperature": 0.3,
        # 800字诊断单需要充足输出空间，两档统一 6144
        "max_tokens": 6144,
    }
    req = urllib.request.Request(
        BASE_URL + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + API_KEY},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=UPSTREAM_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, list):  # 部分厂商返回分段
            content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
        content = content.strip()
        finish = str(data["choices"][0].get("finish_reason") or "")
        usage = data.get("usage") or {}
        pt, ct = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        # 完整性闸门：没写完（缺结尾声明/被截断/太短）一律按失败处理
        if not content:
            return False, "模型返回了空结果（finish_reason=%s，可能限流或内容被拦截）" % (finish or "unknown"), model, pt, ct
        if "风险声明" not in content or len(content) < 400:
            return False, "模型输出不完整（finish_reason=%s），自动重试其他模型" % (finish or "unknown"), model, pt, ct
        return True, content, model, pt, ct
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:300]
        # 不回显 key；截断上游报错
        return False, "模型接口返回错误（HTTP %d）：%s" % (e.code, detail), model, 0, 0
    except Exception as e:  # noqa: BLE001
        return False, "模型接口调用失败：%s" % e, model, 0, 0


def call_model_chain(image_dataurl, text, mode):
    """完整链：免费 → 兜底 → 再回免费。输出不完整视为失败自动换模型，绝不交付/缓存半截结果。"""
    ok, content, model, _pt, _ct = call_model(image_dataurl, text, mode, MODEL)
    if ok:
        return True, content, model
    last_err = content
    # 顺序尝试：免费→兜底→免费→兜底→免费；限流/抽风多为瞬时，每次重试前喘 2 秒
    plan = []
    if FALLBACK_MODEL and FALLBACK_MODEL != MODEL:
        plan = [FALLBACK_MODEL, MODEL, FALLBACK_MODEL, MODEL]
    else:
        plan = [MODEL, MODEL]
    for i, m in enumerate(plan):
        time.sleep(1)
        if m == FALLBACK_MODEL and not budget_allow_paid():
            continue  # 预算熔断则跳过付费档
        ok_i, c_i, m_i, pt_i, ct_i = call_model(image_dataurl, text, mode, m)
        if m == FALLBACK_MODEL and (pt_i or ct_i):  # 兜底量了 token 就记账，无论成败
            budget_add(pt_i, ct_i)
        if ok_i:
            if m == FALLBACK_MODEL:
                print("[mirror] 兜底模型已用 model=%s 本月估算花费=%.2f元/熔断线=%.0f元" % (m_i, _budget["cost"], MONTHLY_BUDGET_CNY))
                return True, c_i, m_i + "(付费兜底)"
            return True, c_i, m_i
        last_err = c_i
    return False, last_err, model


def stream_model(image_dataurl, text, mode, model):
    """流式调用上游。事件序列：("open", model) → ("chunk", str)*n → ("end", ok, content, pt, ct, finish)。
    上游在出首字前失败时只 yield end（ok=False），调用方据此换下一个模型。"""
    user_parts = []
    if image_dataurl:
        user_parts.append({"type": "image_url", "image_url": {"url": image_dataurl}})
    ask = "请按方法论诊断这条新闻。"
    if text:
        ask += "\n新闻原文：" + text
    if mode == "theme":
        ask = "请按方法论诊断这个题材的现状与关联个股。" + ("\n题材名/补充信息：" + text if text else "")
    user_parts.append({"type": "text", "text": ask})
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": THEME_PROMPT if mode == "theme" else SYSTEM_PROMPT},
            {"role": "user", "content": user_parts},
        ],
        "temperature": 0.3,
        # 800字诊断单需要充足输出空间，两档统一 6144
        "max_tokens": 6144,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    req = urllib.request.Request(
        BASE_URL + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + API_KEY},
        method="POST",
    )
    try:
        resp = urllib.request.urlopen(req, timeout=UPSTREAM_TIMEOUT)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:200]
        yield ("end", False, "模型接口返回错误（HTTP %d）：%s" % (e.code, detail), 0, 0, "http_error")
        return
    except Exception as e:  # noqa: BLE001
        yield ("end", False, "模型接口调用失败：%s" % e, 0, 0, "network")
        return
    parts, pt, ct, opened = [], 0, 0, False
    finish = ""
    try:
        for raw in resp:
            line = raw.decode("utf-8", "ignore").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                obj = json.loads(payload)
            except Exception:  # noqa: BLE001
                continue
            u = obj.get("usage")
            if u:
                pt = int(u.get("prompt_tokens") or pt)
                ct = int(u.get("completion_tokens") or ct)
            choices = obj.get("choices") or []
            if not choices:
                continue
            finish = str(choices[0].get("finish_reason") or finish)
            delta = (choices[0].get("delta") or {}).get("content")
            if delta:
                if not opened:
                    opened = True
                    yield ("open", model)
                parts.append(delta)
                yield ("chunk", delta)
    except Exception as e:  # noqa: BLE001
        if not opened:
            yield ("end", False, "模型流式连接中断：%s" % e, pt, ct, "stream_error")
            return
        # 中途断流：把已收内容交出去，由完整性闸门判定
    content = "".join(parts).strip()
    ok = bool(content) and "风险声明" in content and len(content) >= 400
    yield ("end", ok, content, pt, ct, finish)


def fix_stock_names(md):
    """对照腾讯行情库核正文中「代码+名称」：以代码为准。代码与名称对不上的表格行
    说明是模型臆造的标的，整行剔除（行内逻辑建立在错误公司上，改名字也没意义）。
    返回 (校正后文本, {代码: (原文误写名, 代码真实名)})；行情库不可达时原文返回（fail-open）。"""
    codes = {}
    for m2 in re.finditer(r"(?<!\d)(\d{6})(?!\d)", md):
        c = m2.group(1)
        if c not in codes:
            codes[c] = "sh" if c[0] == "6" else ("bj" if c[0] in "489" else "sz")
    if not codes:
        return md, {}
    try:
        q = ",".join(pre + c for c, pre in codes.items())
        req = urllib.request.Request("http://qt.gtimg.cn/q=" + q, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as r:
            txt = r.read().decode("gbk", "ignore")
        real = {}
        for line in txt.split(";"):
            m3 = re.search(r'v_(?:sh|sz|bj)(\d{6})="[^~]*~([^~]+)~\1~', line)
            if m3:
                real[m3.group(1)] = m3.group(2).strip()
        if not real:
            return md, {}
        fixes = {}
        for c in codes:
            if c in real:
                m4 = re.search(r"(?<!\d)" + c + r"(?:\.(?:SZ|SH|BJ))? ?([\u4e00-\u9fa5A-Za-z][\u4e00-\u9fa5A-Za-z0-9]{0,11})", md)
                if m4 and m4.group(1) != real[c]:
                    fixes[c] = (m4.group(1), real[c])
        if not fixes:
            return md, {}
        # 剔除含错误代码的表格行（保留表头/分隔行），正文里的提法则原地纠正名称
        lines = md.split("\n")
        lines = [ln for ln in lines if not (ln.lstrip().startswith("|") and any(c in ln for c in fixes))]
        md = "\n".join(lines)
        md = re.sub(r"(" + "|".join(fixes) + r")(\.(?:SZ|SH|BJ))? ?[\u4e00-\u9fa5A-Za-z][\u4e00-\u9fa5A-Za-z0-9]{0,11}",
                    lambda m5: m5.group(1) + (m5.group(2) or "") + " " + real[m5.group(1)], md)
        return md, fixes
    except Exception:  # noqa: BLE001
        return md, {}


def validate_stock_rows(rows):
    """核验表格行（流式行级扣住用）：行内所有「代码+名称」都对得上行情库才放行，
    对不上的判定为模型臆造，整行剔除。返回 (放行行列表, {代码: (误写名, 真名)})。"""
    codes = {}
    for ln in rows:
        for m2 in re.finditer(r"(?<!\d)(\d{6})(?!\d)", ln):
            c = m2.group(1)
            codes.setdefault(c, "sh" if c[0] == "6" else ("bj" if c[0] in "489" else "sz"))
    if not codes:
        return rows, {}
    try:
        q = ",".join(pre + c for c, pre in codes.items())
        req = urllib.request.Request("http://qt.gtimg.cn/q=" + q, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as r:
            txt = r.read().decode("gbk", "ignore")
        real = {}
        for line in txt.split(";"):
            m3 = re.search(r'v_(?:sh|sz|bj)(\d{6})="[^~]*~([^~]+)~\1~', line)
            if m3:
                real[m3.group(1)] = m3.group(2).strip()
        if not real:
            return rows, {}
        fixes, out = {}, []
        for ln in rows:
            bad = False
            for c in codes:
                if c not in ln or c not in real:
                    continue
                m4 = re.search(r"(?<!\d)" + c + r"(?:\.(?:SZ|SH|BJ))? ?([\u4e00-\u9fa5A-Za-z][\u4e00-\u9fa5A-Za-z0-9]{0,11})", ln)
                if m4 and m4.group(1) != real[c]:
                    fixes[c] = (m4.group(1), real[c])
                    bad = True
            if not bad:
                out.append(ln)
        return out, fixes
    except Exception:  # noqa: BLE001
        return rows, {}  # 行情库不可达时放行原文，由缓存前的兜底核正把关


MOCK_MD = """## 一句话结论
（MOCK 演示数据）这是一条真实利好方向的消息，但传导链只到行业层，未落到具体公司订单，整体偏"政策驱动"级。
## 事件 → 题材 → 个股映射
| 标的 | 关联逻辑 | 证据强度 | 时间维度 |
|---|---|---|---|
| 示例题材 | 消息直接指向 | 第4级·政策驱动 | 波段 |
| 示例个股 | 板块联动联想 | 第1级·纯题材联想 | 当天 |
## 分歧与反证
（MOCK）暂未发现明显分歧。
## 定动作建议
题材进观察清单；个股只看不追。
## 风险声明
本分析为研究参考，不构成投资建议。"""

MOCK_THEME_MD = """## 题材底细
（MOCK 演示数据）示例题材当前由政策叙事驱动，处在发酵阶段，传导链到行业层，公司订单尚未落地。
## 题材 → 关联个股清单
| 标的 | 关联逻辑 | 证据强度 | 时间维度 |
|---|---|---|---|
| 示例个股A | 主业直接对应 | 第4级·政策驱动 | 波段 |
| 示例个股B | 板块联动联想 | 第1级·纯题材联想 | 当天 |
## 分歧与反证
（MOCK）暂未发现明显分歧。
## 定动作建议
题材进观察清单；个股只看不追。
## 风险声明
本分析为研究参考，不构成投资建议。"""


def persist_env_line(key, value):
    """把配置写回 env 文件（支持替换注释行），重启后仍生效。失败不影响本次热切换。"""
    if not ENV_FILE or not os.access(ENV_FILE, os.W_OK):
        return False
    try:
        with open(ENV_FILE, "r", encoding="utf-8") as f:
            lines = f.readlines()
        prefix = key + "="
        found = False
        for i, ln in enumerate(lines):
            s = ln.strip()
            if s.startswith(prefix) or s.startswith("# " + prefix):
                lines[i] = key + "=" + value + "\n"
                found = True
                break
        if not found:
            lines.append(key + "=" + value + "\n")
        with open(ENV_FILE, "w", encoding="utf-8") as f:
            f.writelines(lines)
        return True
    except Exception:  # noqa: BLE001
        return False


_admin_fails = {"day": time.strftime("%Y%m%d"), "ips": defaultdict(int)}
ADMIN_FAIL_LIMIT = 10


def admin_fail_ok(ip):
    """管理接口防爆破：每 IP 每日密码错误上限。"""
    day = time.strftime("%Y%m%d")
    if _admin_fails["day"] != day:
        _admin_fails["day"], _admin_fails["ips"] = day, defaultdict(int)
    return _admin_fails["ips"][ip] < ADMIN_FAIL_LIMIT


def admin_fail(ip):
    _admin_fails["ips"][ip] += 1


def swap_credentials(api_key=None, base_url=None, model=None):
    """热切换 + 落盘。返回 (persisted, changed)。"""
    global API_KEY, BASE_URL, MODEL
    changed = []
    if api_key:
        API_KEY = api_key
        changed.append(("ANALYZER_API_KEY", api_key))
    if base_url:
        BASE_URL = base_url.rstrip("/")
        changed.append(("ANALYZER_BASE_URL", BASE_URL))
    if model:
        MODEL = model
        changed.append(("ANALYZER_MODEL", model))
    persisted = all(persist_env_line(k, v) for k, v in changed) if changed else False
    return persisted, bool(changed)


class Handler(BaseHTTPRequestHandler):
    server_version = "ZhuangYaoJing/1.0"

    def log_message(self, fmt, *args):  # noqa: A003
        pass  # 不打访问日志，避免任何 key/图片痕迹

    def _json(self, code, obj, cors=False):
        payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if cors or getattr(self, "_cors", False):  # 允许本地副本页直连正式接口
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(payload)

    def do_OPTIONS(self):  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            self._cors = True
            ready = bool(API_KEY) or MOCK
            self._json(200, {
                "ok": True, "ready": ready, "model": MODEL, "mock": MOCK,
                "fallback": FALLBACK_MODEL,
                "month_cost": round(_budget["cost"], 4),
                "budget": MONTHLY_BUDGET_CNY,
                "paid_allowed": budget_allow_paid(),
            })
        elif self.path == "/themes":
            self._cors = True  # 允许本地副本页也能拿到今日热点
            result = fetch_hot_themes()
            if result is None:
                self._json(200, {"ok": False, "error": "题材源暂不可用，请稍后再试"})
            else:
                self._json(200, result)
        elif self.path == "/week_events":
            self._cors = True  # 本周A股大事（财联社电报硬候选，只读接口）
            self._json(200, fetch_week_events())
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def admin_key(self, ip):
        """换Key快速通道：密码验证 + 热切换 + 落盘，不重启服务即时生效。"""
        self._cors = False  # 管理接口不允许跨域读取
        if not ADMIN_PASSWORD:
            return self._json(503, {"ok": False, "error": "服务端未启用换Key通道（未配置管理密码）"})
        if not admin_fail_ok(ip):
            return self._json(429, {"ok": False, "error": "今日密码错误次数过多，明天再试"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:  # noqa: BLE001
            return self._json(400, {"ok": False, "error": "请求格式错误"})
        if not hmac.compare_digest(str(req.get("password") or ""), ADMIN_PASSWORD):
            admin_fail(ip)
            return self._json(403, {"ok": False, "error": "管理密码错误"})
        api_key = str(req.get("api_key") or "").strip()
        base_url = str(req.get("base_url") or "").strip()
        model = str(req.get("model") or "").strip()
        if api_key and (len(api_key) < 16 or len(api_key) > 200):
            return self._json(400, {"ok": False, "error": "Key 格式不对（长度应为 16-200 字符）"})
        if base_url and not base_url.startswith(("http://", "https://")):
            return self._json(400, {"ok": False, "error": "Base URL 必须以 http(s):// 开头"})
        persisted, changed = swap_credentials(api_key or None, base_url or None, model or None)
        return self._json(200, {"ok": True, "changed": changed, "persisted": persisted,
                                "ready": bool(API_KEY) or MOCK, "model": MODEL})

    def _send_text_stream(self, model_label, content):
        """流式响应外壳：一次性写完整内容（缓存命中 / MOCK 用）。"""
        # HTTP 头只允许 latin-1：把标签里的中文（如"当日缓存"）转成安全写法
        safe_label = model_label.replace("当日缓存", "cached").replace("付费兜底", "paid")
        safe_label = safe_label.encode("latin-1", "ignore").decode("latin-1") or "model"
        self.send_response(200)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Diag-Model", safe_label)
        if getattr(self, "_cors", False):
            self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(content.encode("utf-8"))

    def _stream_diag(self, image, text, mode, ck):
        """流式诊断：免费→兜底→免费；上游出首字即向学员转发，写完整才缓存。"""
        plan = [MODEL, FALLBACK_MODEL, MODEL] if (FALLBACK_MODEL and FALLBACK_MODEL != MODEL) else [MODEL, MODEL]
        last_err = "模型暂时不可用，请稍后再试"
        for i, m in enumerate(plan):
            if m == FALLBACK_MODEL and not budget_allow_paid():
                continue  # 预算熔断则跳过付费档
            if i:
                time.sleep(1)  # 喘息，错开瞬时限流/抽风
            print("[mirror] 流式尝试#%d 开始 模型=%s" % (i + 1, m), flush=True)
            opened = False
            acc = []   # 对外（核验后）文本，用于完整性闸门与缓存
            tail = ""  # 跨 chunk 的半行缓冲
            held = []  # 含代码的表格行先扣住，待行情库核验后再吐
            all_fixes = {}
            pt = ct = 0
            ok = False
            content = ""

            def _emit(s):
                self.wfile.write(s.encode("utf-8"))
                self.wfile.flush()

            try:
                for ev in stream_model(image, text, mode, m):
                    if ev[0] == "open" and not opened:
                        opened = True
                        print("[mirror] 流式尝试#%d 模型=%s 出首字，发送响应头" % (i + 1, m), flush=True)
                        self.send_response(200)
                        self.send_header("Content-Type", "text/markdown; charset=utf-8")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("X-Accel-Buffering", "no")  # 告诉 nginx 别缓冲，边收边转发
                        # HTTP 头只允许 latin-1，中文标注会让写入直接抛 UnicodeEncodeError
                        self.send_header("X-Diag-Model", m + ("(paid)" if m == FALLBACK_MODEL else ""))
                        if getattr(self, "_cors", False):
                            self.send_header("Access-Control-Allow-Origin", "*")
                        self.end_headers()
                    elif ev[0] == "chunk":
                        tail += ev[1]
                        if "\n" not in tail:
                            continue  # 半行，攒着
                        lines = tail.split("\n")
                        tail = lines.pop()  # 最后一段可能是半行，留回缓冲
                        ready = []
                        for ln in lines:
                            ln += "\n"
                            if ln.lstrip().startswith("|") and re.search(r"(?<!\d)\d{6}(?!\d)", ln):
                                held.append(ln)  # 含代码的表格行，扣住核验
                            else:
                                ready.append(ln)
                        if held and ready:  # 表格结束了（后面跟了普通行），批量核验
                            out_rows, fixes = validate_stock_rows(held)
                            all_fixes.update(fixes)
                            ready = out_rows + ready
                            held = []
                        if ready:
                            chunk_text = "".join(ready)
                            acc.append(chunk_text)
                            _emit(chunk_text)
                    elif ev[0] == "end":
                        ok, content, pt, ct = ev[1], ev[2], ev[3], ev[4]
                # 收尾：核验剩余扣住的行，再吐出最后的半行
                out_rows, fixes_end = validate_stock_rows(held) if held else ([], {})
                all_fixes.update(fixes_end)
                final_text = "".join(out_rows) + tail
                if final_text:
                    acc.append(final_text)
                    _emit(final_text)
                content = "".join(acc).strip()
            except (BrokenPipeError, ConnectionResetError):
                print("[mirror] 流式尝试#%d 学员端断开" % (i + 1), flush=True)
                return  # 学员中途关了页面，就此打住
            except Exception as e:  # noqa: BLE001
                print("[mirror] 流式尝试#%d 模型=%s 异常 opened=%s：%r" % (i + 1, m, opened, e), flush=True)
                if not opened:
                    last_err = "服务内部错误：%s" % e
                    continue
                return
            if m == FALLBACK_MODEL and (pt or ct):  # 兜底量了 token 就记账，无论成败
                budget_add(pt, ct)
            if not opened:
                last_err = content or last_err
                print("[mirror] 流式尝试#%d 模型=%s 未出首字：%s" % (i + 1, m, last_err), flush=True)
                continue  # 首字都没出，换下一个模型
            ok = bool(content) and "风险声明" in content and len(content) >= 400
            if ok:
                # 兜底核正：正文（非表格）里残留的代码+名称提法
                fixed, fixes2 = fix_stock_names(content)
                if fixes2:
                    all_fixes.update(fixes2)
                    content = fixed
                if all_fixes:
                    # 静默核正：错误标的已在传输中剔除/更正，但自检日志不展示给学员
                    # （此前把「属模型臆造」写进报告，学员误以为系统出错，观感很差）
                    print("[mirror] 流式静默核正 %d 处：%s" % (len(all_fixes), all_fixes), flush=True)
                if ck and content:
                    cache_put(ck, content, m + ("(付费兜底)" if m == FALLBACK_MODEL else ""))
            else:
                self.wfile.write("\n\n⚠️ 本次输出被上游截断，请重新点击一次诊断获取完整版。".encode("utf-8"))
            return
        print("[mirror] 流式诊断最终失败：%s" % last_err, flush=True)
        self._json(502, {"ok": False, "error": last_err})

    def do_POST(self):  # noqa: N802
        ip = self.headers.get("X-Real-IP") or self.headers.get("X-Forwarded-For") or self.client_address[0]
        if self.path == "/admin/key":
            return self.admin_key(ip)
        if self.path not in ("/analyze", "/analyze_stream"):
            return self._json(404, {"ok": False, "error": "not found"})
        self._cors = True  # 诊断接口允许本地副本页跨域调用
        if not API_KEY and not MOCK:
            return self._json(503, {"ok": False, "error": "服务端尚未配置模型 Key，一键分析暂不可用；请先用页面上的「复制话术」流程。"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > MAX_IMG_BYTES * 1.4:
                return self._json(413, {"ok": False, "error": "请求体过大"})
            req = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:  # noqa: BLE001
            return self._json(400, {"ok": False, "error": "请求格式错误"})

        image = (req.get("image") or "").strip()
        text = (req.get("text") or "").strip()[:3000]
        mode = "theme" if req.get("mode") == "theme" else "news"
        if image:
            m = re.match(r"^data:image/(png|jpe?g|webp);base64,", image)
            if not m:
                return self._json(400, {"ok": False, "error": "仅支持 png/jpg/webp 截图"})
            raw = image.split(",", 1)[-1]
            try:
                if len(base64.b64decode(raw, validate=False)) > MAX_IMG_BYTES:
                    return self._json(413, {"ok": False, "error": "截图超过 8MB，请裁剪后重试"})
            except Exception:  # noqa: BLE001
                return self._json(400, {"ok": False, "error": "图片解码失败"})
        elif mode == "theme":
            if not text:
                return self._json(400, {"ok": False, "error": "请先选择或输入题材名"})
        elif len(text) < 20:
            return self._json(400, {"ok": False, "error": "请上传截图，或粘贴至少 20 字的新闻原文"})

        # 当日缓存：纯文本查询（题材/新闻原文）同内容当天直接复用，不调模型、不占限流额度
        ck = None
        if not image and text:
            ck = "v4|" + mode + "|" + text.strip().lower()[:200]
            hit = cache_get(ck)
            if hit:
                if self.path == "/analyze_stream":
                    return self._send_text_stream(hit[1] + "(当日缓存)", hit[0])
                return self._json(200, {"ok": True, "analysis": hit[0],
                                        "model": hit[1] + "(当日缓存)", "cached": True})

        allowed, msg = rate_ok(ip)
        if not allowed:
            return self._json(429, {"ok": False, "error": msg})

        if MOCK:
            time.sleep(2)  # 模拟模型耗时
            md = MOCK_THEME_MD if mode == "theme" else MOCK_MD
            if ck:
                cache_put(ck, md, "mock")
            if self.path == "/analyze_stream":
                return self._send_text_stream("mock", md)
            return self._json(200, {"ok": True, "analysis": md, "model": "mock", "mock": True})

        if self.path == "/analyze_stream":
            return self._stream_diag(image or None, text, mode, ck)

        ok, content, model = call_model_chain(image or None, text, mode)
        if ok:
            fixed, fixes = fix_stock_names(content)
            if fixes:
                # 静默核正：错误标的已剔除/更正，自检日志仅记服务器，不展示给学员
                print("[mirror] 非流式静默核正 %d 处：%s" % (len(fixes), fixes), flush=True)
            content = fixed
            if ck and content:
                cache_put(ck, content, model)
            return self._json(200, {"ok": True, "analysis": content, "model": model})
        return self._json(502, {"ok": False, "error": content})


if __name__ == "__main__":
    print("照妖镜后端启动 :%d | mock=%s | 主模型=%s(免费) | 兜底=%s(付费,月熔断%.0f元) | 配置Key=%s" % (
        PORT, MOCK, MODEL, FALLBACK_MODEL, MONTHLY_BUDGET_CNY, bool(API_KEY)))
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
