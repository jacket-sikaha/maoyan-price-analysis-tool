import os
import json
import pprint
import time
import random
import logging
import threading
import tkinter as tk
from tkinter import ttk, messagebox, Toplevel, font
from typing import List, Dict, Optional, Tuple
from dataclasses import dataclass

import requests
import pandas as pd

# ========== 日志配置 ==========
logger = logging.getLogger("maoyan_crawler")
logger.setLevel(logging.DEBUG)

_log_file_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "maoyan_api.log")
_fh = logging.FileHandler(_log_file_path, encoding="utf-8")
_fh.setLevel(logging.DEBUG)
_fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
logger.addHandler(_fh)

logger.info("=" * 60)
logger.info("猫眼爬虫日志启动")

# ========== 基础配置 ==========
MOBILE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/16.0 Mobile/15E148 Safari/604.1"
    ),
    "Referer": "https://m.maoyan.com/",
    "Accept": "application/json, text/plain, */*",
}

PC_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Referer": "https://maoyan.com/films",
    "Accept": "application/json, text/javascript, */*",
}

BASE_MOBILE_URL = "https://m.maoyan.com/ajax"
BASE_PC_URL = "https://maoyan.com/ajax"


@dataclass
class ShowInfo:
    cinema_name: str
    cinema_address: str
    distance_km: float
    show_date: str            # 播放日期 YYYY-MM-DD
    show_time: str
    end_time: str
    hall_name: str
    language: str
    price: float             # sellPr 原价（stonefont解码）
    vip_price: float = 0.0   # 影城卡/会员价


# ========== 城市数据加载（从 city_data_clean.json，含拼音和坐标） ==========
_CITY_DATA_CACHE: Optional[List[dict]] = None

def _load_city_data() -> List[dict]:
    """从 city_data_clean.json 加载全国城市数据，返回按拼音排序的列表"""
    global _CITY_DATA_CACHE
    if _CITY_DATA_CACHE is not None:
        return _CITY_DATA_CACHE
    script_dir = os.path.dirname(os.path.abspath(__file__))
    json_path = os.path.join(script_dir, "city_data_clean.json")
    result: List[dict] = []
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        cities_group = raw.get("cities", {})
        for initial_key, city_list in cities_group.items():
            for city in city_list:
                pos = city.get("position", {})
                result.append({
                    "id": city["id"],
                    "name": city["name"],
                    "pinyin": city.get("pinyin", ""),
                    "initial": initial_key,  # a-z 拼音首字母
                    "lat": pos.get("lat"),
                    "lng": pos.get("lng"),
                })
        result.sort(key=lambda x: x["pinyin"])
        _CITY_DATA_CACHE = result
    except Exception:
        _CITY_DATA_CACHE = []
    return _CITY_DATA_CACHE


# ========== 爬虫核心类（全接口动态数据） ==========
class MaoyanNearbyCrawler:
    def __init__(self, delay_range: tuple = (1.0, 2.0)):
        self.mobile_session = requests.Session()
        self.mobile_session.headers.update(MOBILE_HEADERS)
        self.pc_session = requests.Session()
        self.pc_session.headers.update(PC_HEADERS)
        self.delay_min, self.delay_max = delay_range

    def _request(self, session: requests.Session, url: str, params: dict = None) -> Optional[dict]:
        # 提取接口名用于日志
        api_name = url.split("/ajax/", 1)[-1] if "/ajax/" in url else url.rsplit("/", 1)[-1]
        start_time = time.time()
        for attempt in range(3):
            try:
                resp = session.get(url, params=params, timeout=8)
                resp.raise_for_status()
                elapsed = round(time.time() - start_time, 2)
                data = resp.json()
                logger.info(f"[HTTP OK] {api_name} | params={params} | {resp.status_code} | {elapsed}s | size={len(resp.content)}B")
                return data
            except Exception as e:
                elapsed = round(time.time() - start_time, 2)
                logger.warning(f"[HTTP FAIL] {api_name} | params={params} | attempt={attempt+1}/3 | {elapsed}s | error={e}")
                time.sleep(1 + attempt)
        logger.error(f"[HTTP GIVEUP] {api_name} | params={params} | 3次重试全部失败")
        return None
    # -------------------- 官方标准接口：城市+区县 --------------------
    # 猫眼已于2024年下线 /ajax/cities 和 /ajax/filterInfo 接口，
    # 这里内置一份主要城市ID映射表（猫眼城市ID长期稳定，ci=1永远是北京）。
    # 区县数据改为从 /ajax/filterCinemas 接口动态拉取。
    # -------------------- 官方标准接口：城市+区县 --------------------
    # 城市ID由filterCinemas接口实测验证（2026-06-24），共64个主要城市。
    # 猫眼已下线/ajax/cities，这里使用经实际探测确认的ID映射。
    # 区县数据通过 /ajax/filterCinemas?ci={city_id}&movieId=0 动态拉取。
    # -------------------- 官方标准接口：城市+区县 --------------------
    # 城市ID由 /ajax/filterCinemas 接口实测验证（2026-06-24），共80+个主要城市。
    # 猫眼已下线 /ajax/cities，这里使用经实际探测确认的ID映射。
    # 区县数据通过 /ajax/filterCinemas?ci={city_id}&movieId=0 动态拉取。
    # -------------------- 官方标准接口：城市+区县 --------------------
    # 完整城市ID映射表，从 m.maoyan.com/city/ 页面内置数据提取（2026-06-24），共1094个城市。
    # 猫眼已下线 /ajax/cities 接口，这里使用页面内嵌的完整城市数据。
    # 区县数据通过 /ajax/filterCinemas?ci={city_id}&movieId=0 动态拉取。
    _CITY_MAP: Dict[str, int] = {
        "阿坝": 319,
        "阿克苏": 394,
        "阿拉善盟": 150,
        "阿勒泰": 400,
        "阿勒泰市": 1126,
        "阿荣旗": 1229,
        "安福": 1068,
        "安化": 1008,
        "安吉": 490,
        "安康": 359,
        "安陆市": 1245,
        "安宁": 873,
        "安平": 807,
        "安庆": 197,
        "安丘": 588,
        "安顺": 324,
        "安溪": 844,
        "安阳": 238,
        "安岳": 699,
        "安州区": 1212,
        "鞍山": 151,
        "巴彦淖尔": 146,
        "巴彦县": 1193,
        "巴中": 317,
        "巴州": 393,
        "霸州": 575,
        "白城": 167,
        "白山": 165,
        "白银": 363,
        "百色": 297,
        "蚌埠": 88,
        "包头": 140,
        "宝丰": 783,
        "宝鸡": 353,
        "宝应": 602,
        "保定": 84,
        "保山": 332,
        "北安市": 1165,
        "北碚": 731,
        "北海": 292,
        "北京": 1,
        "北流": 681,
        "北镇市": 1141,
        "本溪": 153,
        "毕节": 327,
        "璧山": 946,
        "宾阳": 994,
        "彬县": 915,
        "滨海": 533,
        "滨州": 233,
        "亳州": 204,
        "博爱": 698,
        "博白县": 1102,
        "博尔塔拉": 392,
        "博罗县": 1098,
        "博山": 952,
        "博兴": 852,
        "苍南": 624,
        "苍溪县": 1150,
        "沧州": 127,
        "曹妃甸": 746,
        "曹县": 883,
        "岑溪": 811,
        "茶陵": 1097,
        "昌吉": 391,
        "昌乐": 737,
        "昌黎": 801,
        "昌邑": 527,
        "常德": 268,
        "常宁市": 1092,
        "常山": 993,
        "常熟": 422,
        "常州": 89,
        "巢湖": 202,
        "朝阳": 160,
        "潮安": 970,
        "潮州": 287,
        "郴州": 271,
        "成安": 798,
        "成都": 59,
        "成武县": 1201,
        "承德": 126,
        "承德县": 700,
        "城固": 909,
        "澄江县": 1205,
        "池州": 205,
        "茌平": 877,
        "赤壁": 653,
        "赤峰": 142,
        "赤水": 1018,
        "崇明区": 1164,
        "崇州": 646,
        "崇左": 301,
        "滁州": 199,
        "楚雄": 337,
        "淳安": 660,
        "慈利": 1078,
        "慈溪": 451,
        "磁县": 767,
        "从化": 421,
        "达拉特旗": 874,
        "达州": 315,
        "大安市": 1076,
        "大厂回族自治县": 1233,
        "大丰": 477,
        "大理": 341,
        "大荔": 836,
        "大连": 65,
        "大庆": 90,
        "大石桥": 599,
        "大通": 679,
        "大同": 129,
        "大洼": 945,
        "大悟县": 1243,
        "大兴安岭": 178,
        "大冶": 600,
        "大邑": 971,
        "大竹": 910,
        "丹东": 154,
        "丹阳": 431,
        "单县": 830,
        "郸城": 835,
        "儋州": 571,
        "当阳": 491,
        "砀山": 974,
        "道县": 1035,
        "德宏": 342,
        "德清": 467,
        "德阳": 305,
        "德州": 231,
        "灯塔": 651,
        "登封": 552,
        "邓州": 662,
        "迪庆": 344,
        "电白": 750,
        "垫江": 1177,
        "调兵山": 642,
        "定安县": 1168,
        "定边县": 1208,
        "定陶区": 1204,
        "定西": 370,
        "定远县": 1242,
        "定州": 765,
        "东方": 686,
        "东港": 539,
        "东莞": 91,
        "东光": 999,
        "东海": 754,
        "东明县": 1203,
        "东平": 738,
        "东台": 478,
        "东兴": 635,
        "东阳": 455,
        "东营": 223,
        "都江堰": 576,
        "敦化": 978,
        "敦煌": 434,
        "峨眉山": 417,
        "额尔古纳": 568,
        "额敏县": 1172,
        "鄂尔多斯": 144,
        "鄂州": 254,
        "恩平": 989,
        "恩施": 261,
        "繁昌": 774,
        "范县": 742,
        "方城": 1052,
        "防城港": 293,
        "肥城": 545,
        "肥东县": 1241,
        "肥西县": 1142,
        "肥乡": 792,
        "费县": 916,
        "分宜": 1070,
        "汾阳": 677,
        "丰城": 735,
        "丰都": 1231,
        "丰宁": 924,
        "丰县": 862,
        "封丘": 827,
        "凤城": 665,
        "凤凰": 480,
        "凤台": 980,
        "凤翔县": 1152,
        "奉化": 540,
        "奉节": 1230,
        "奉新": 1031,
        "扶风": 861,
        "扶沟": 937,
        "扶绥县": 1084,
        "佛冈": 921,
        "佛山": 92,
        "涪陵": 427,
        "福安": 1195,
        "福鼎市": 1202,
        "福清": 462,
        "福州": 44,
        "抚顺": 152,
        "抚松": 869,
        "抚州": 220,
        "府谷县": 1209,
        "阜康": 689,
        "阜宁": 535,
        "阜新": 156,
        "阜阳": 200,
        "富顺": 888,
        "富阳": 416,
        "富源县": 1066,
        "盖州": 638,
        "甘南": 373,
        "甘孜": 320,
        "赣榆": 753,
        "赣州": 217,
        "高安": 771,
        "高碑店": 629,
        "高陵": 866,
        "高密": 589,
        "高平": 601,
        "高阳": 854,
        "高邮": 521,
        "高州": 631,
        "藁城": 595,
        "格尔木": 702,
        "个旧": 630,
        "公安": 911,
        "公主岭": 581,
        "巩义": 553,
        "共青城": 787,
        "古交": 691,
        "固始县": 1104,
        "固原": 385,
        "灌南": 752,
        "灌云": 751,
        "光山县": 1239,
        "光泽": 1174,
        "广安": 314,
        "广德": 780,
        "广汉": 593,
        "广饶": 541,
        "广元": 307,
        "广州": 20,
        "贵港": 295,
        "贵阳": 107,
        "桂林": 93,
        "桂平": 570,
        "哈尔滨": 105,
        "哈密": 390,
        "海安": 623,
        "海沧": 964,
        "海城": 506,
        "海东": 375,
        "海口": 94,
        "海林": 685,
        "海伦市": 1130,
        "海门": 519,
        "海南州": 378,
        "海宁": 424,
        "海西": 381,
        "海盐": 726,
        "海阳": 573,
        "邯郸": 123,
        "含山": 793,
        "韩城": 832,
        "汉南区": 1124,
        "汉阴": 772,
        "汉中": 357,
        "杭州": 50,
        "合川": 732,
        "合肥": 56,
        "合江县": 1145,
        "合浦县": 1086,
        "和县": 794,
        "河池": 299,
        "河间市": 1080,
        "河津": 598,
        "河口": 881,
        "河源": 284,
        "菏泽": 234,
        "贺兰县": 1105,
        "贺州": 298,
        "鹤壁": 239,
        "鹤岗": 170,
        "鹤山": 504,
        "黑河": 176,
        "横店": 851,
        "横山区": 1234,
        "衡东县": 1091,
        "衡山县": 1090,
        "衡水": 128,
        "衡阳": 265,
        "衡阳县": 1088,
        "红河": 338,
        "洪洞": 867,
        "洪湖": 928,
        "侯马": 579,
        "呼和浩特": 139,
        "呼伦贝尔": 145,
        "葫芦岛": 95,
        "湖州": 186,
        "户县": 799,
        "花都": 410,
        "华容": 8001,
        "华亭": 856,
        "华阴": 564,
        "滑县": 816,
        "化州": 672,
        "桦甸": 505,
        "怀化": 273,
        "怀宁": 1005,
        "怀仁": 806,
        "怀远县": 1042,
        "淮安": 180,
        "淮北": 195,
        "淮南": 193,
        "淮阳": 758,
        "环县": 1185,
        "黄冈": 258,
        "黄骅": 650,
        "黄陵县": 1206,
        "黄山": 198,
        "黄石": 250,
        "潢川县": 1103,
        "珲春": 977,
        "辉南": 894,
        "辉县": 800,
        "会泽县": 1065,
        "惠安": 825,
        "惠东": 471,
        "惠阳": 472,
        "惠州": 281,
        "霍邱": 975,
        "霍州": 645,
        "鸡西": 169,
        "吉安": 218,
        "吉安县": 1028,
        "吉林": 161,
        "吉水县": 1029,
        "即墨": 664,
        "集安": 678,
        "集美": 963,
        "济南": 96,
        "济宁": 225,
        "济源": 249,
        "佳木斯": 173,
        "嘉善": 489,
        "嘉祥": 899,
        "嘉兴": 185,
        "嘉鱼县": 1153,
        "嘉峪关": 409,
        "郏县": 785,
        "监利": 831,
        "简阳": 605,
        "建德": 594,
        "建湖": 536,
        "建水县": 1085,
        "建阳": 756,
        "江川县": 1032,
        "江都": 948,
        "江华瑶族自治县": 1038,
        "江津": 871,
        "江门": 277,
        "江山": 510,
        "江阴": 404,
        "江永": 1061,
        "江油": 927,
        "胶州": 583,
        "蛟河": 725,
        "焦作": 97,
        "揭阳": 288,
        "介休": 636,
        "金昌": 362,
        "金湖": 956,
        "金华": 188,
        "金沙": 1001,
        "金坛": 460,
        "金堂": 788,
        "金乡": 900,
        "锦州": 98,
        "晋城": 132,
        "晋江": 420,
        "晋宁县": 1059,
        "晋中": 134,
        "晋州": 544,
        "缙云": 913,
        "京山": 918,
        "泾县": 1003,
        "荆门": 255,
        "荆州": 257,
        "精河县": 1194,
        "景德镇": 213,
        "靖边": 1146,
        "靖江": 439,
        "靖西县": 1197,
        "九江": 115,
        "酒泉": 368,
        "莒南": 941,
        "巨野": 882,
        "句容": 515,
        "鄄城县": 1134,
        "浚县": 863,
        "喀什地区": 396,
        "开封": 235,
        "开化": 990,
        "开平": 502,
        "开阳": 1002,
        "开州区": 748,
        "克拉玛依": 388,
        "垦利": 880,
        "库尔勒": 603,
        "宽城": 925,
        "奎屯": 643,
        "昆明": 114,
        "昆山": 403,
        "拉萨": 345,
        "来宾": 300,
        "莱芜": 229,
        "莱西": 620,
        "莱阳": 561,
        "莱州": 529,
        "兰考县": 1110,
        "兰陵": 939,
        "兰溪": 476,
        "兰州": 361,
        "蓝山": 1060,
        "蓝田": 809,
        "阆中": 634,
        "廊坊": 106,
        "老河口": 659,
        "乐昌": 513,
        "乐东": 1171,
        "乐陵": 611,
        "乐平": 632,
        "乐清": 470,
        "乐山": 310,
        "乐亭": 744,
        "雷州": 934,
        "耒阳": 509,
        "冷水江": 606,
        "澧县": 1010,
        "醴陵": 619,
        "丽江": 334,
        "丽水": 192,
        "利川": 655,
        "利津": 902,
        "利辛": 1121,
        "溧水区": 1143,
        "溧阳": 450,
        "连江": 724,
        "连云港": 179,
        "连州": 683,
        "涟水": 976,
        "涟源市": 1037,
        "廉江": 628,
        "凉山": 321,
        "梁平": 1178,
        "梁山": 896,
        "辽阳": 157,
        "辽源": 163,
        "辽中": 1011,
        "聊城": 232,
        "林州": 815,
        "临安": 542,
        "临沧": 336,
        "临汾": 137,
        "临高县": 1183,
        "临海": 461,
        "临江": 690,
        "临澧": 1119,
        "临清": 537,
        "临朐": 739,
        "临泉县": 1247,
        "临沭": 951,
        "临潼": 808,
        "临夏": 372,
        "临猗": 889,
        "临沂": 230,
        "临邑": 905,
        "临颍": 1056,
        "临漳": 791,
        "灵宝": 596,
        "灵丘县": 1133,
        "灵山": 675,
        "灵石": 789,
        "凌海": 670,
        "陵川": 919,
        "陵水": 688,
        "浏阳": 617,
        "柳河": 868,
        "柳州": 290,
        "六安": 203,
        "六盘水": 322,
        "龙海": 618,
        "龙口": 492,
        "龙泉": 912,
        "龙岩": 211,
        "龙游": 938,
        "隆昌": 823,
        "隆化县": 1083,
        "隆回": 1064,
        "隆尧": 930,
        "陇南": 371,
        "娄底": 274,
        "卢氏县": 1079,
        "芦溪": 1073,
        "庐江县": 1040,
        "泸县": 1144,
        "泸州": 304,
        "鲁山": 786,
        "陆川县": 1225,
        "陆丰": 567,
        "鹿泉": 652,
        "鹿邑": 839,
        "禄丰县": 1138,
        "栾城": 766,
        "栾川": 935,
        "滦南": 674,
        "滦县": 745,
        "罗定市": 1163,
        "罗平县": 1034,
        "罗源县": 1184,
        "洛川县": 1147,
        "洛宁": 1087,
        "洛阳": 236,
        "漯河": 242,
        "吕梁": 138,
        "麻城": 668,
        "马鞍山": 194,
        "满洲里": 572,
        "茂名": 279,
        "眉山": 312,
        "眉县": 848,
        "梅河口": 584,
        "梅州": 282,
        "蒙城": 1122,
        "蒙阴": 944,
        "蒙自市": 1116,
        "勐腊县": 1210,
        "孟津": 838,
        "孟州": 694,
        "米易县": 1216,
        "汨罗": 590,
        "泌阳": 887,
        "密山": 566,
        "绵阳": 306,
        "绵竹": 906,
        "渑池": 872,
        "民权": 860,
        "闽侯县": 1219,
        "明光": 610,
        "明水县": 1222,
        "冥王星": 8000,
        "漠河": 563,
        "牟平": 846,
        "牡丹江": 175,
        "南安": 621,
        "南部县": 1053,
        "南昌": 83,
        "南充": 311,
        "南和": 1013,
        "南京": 55,
        "南乐": 741,
        "南陵": 775,
        "南宁": 99,
        "南皮县": 1075,
        "南平": 210,
        "南沙": 547,
        "南通": 82,
        "南雄": 687,
        "南阳": 244,
        "讷河": 682,
        "内黄": 979,
        "内江": 309,
        "内丘": 931,
        "嫩江县": 1166,
        "宁波": 51,
        "宁德": 212,
        "宁国": 781,
        "宁海": 512,
        "宁津": 820,
        "宁晋": 813,
        "宁陵": 1112,
        "宁乡": 520,
        "宁阳": 779,
        "宁远县": 1224,
        "怒江": 343,
        "攀枝花": 303,
        "盘锦": 158,
        "盘县": 842,
        "磐石": 761,
        "沛县": 833,
        "彭水苗族土家族自治县": 1232,
        "彭州": 585,
        "蓬莱": 587,
        "邳州": 493,
        "平顶山": 237,
        "平度": 582,
        "平果": 991,
        "平湖": 524,
        "平江": 847,
        "平凉": 367,
        "平罗县": 1106,
        "平南县": 1226,
        "平山": 893,
        "平潭": 805,
        "平阳": 972,
        "平遥": 987,
        "平邑": 950,
        "平阴县": 1156,
        "平舆": 960,
        "平原": 777,
        "萍乡": 214,
        "泊头市": 1074,
        "鄱阳": 701,
        "莆田": 207,
        "蒲城": 837,
        "濮阳": 240,
        "濮阳县": 849,
        "浦江": 730,
        "普洱": 335,
        "普宁": 546,
        "七台河": 174,
        "栖霞": 914,
        "齐河": 727,
        "齐齐哈尔": 109,
        "祁东县": 1089,
        "祁县": 1188,
        "岐山县": 1139,
        "淇县": 864,
        "杞县": 1115,
        "启东": 500,
        "迁安": 430,
        "潜江": 550,
        "潜山": 1004,
        "黔东南": 328,
        "黔南": 329,
        "黔西南": 326,
        "钦州": 294,
        "秦皇岛": 122,
        "沁阳": 644,
        "青岛": 60,
        "青冈县": 1131,
        "青田": 922,
        "青县": 1020,
        "青阳县": 1220,
        "青州": 496,
        "清丰": 740,
        "清河": 929,
        "清远": 286,
        "庆安县": 1107,
        "庆阳": 369,
        "庆云": 998,
        "邛崃": 647,
        "琼海": 418,
        "曲阜": 507,
        "曲靖": 330,
        "衢州": 189,
        "全椒": 865,
        "泉州": 110,
        "仁怀": 475,
        "仁寿": 749,
        "任丘": 917,
        "日喀则": 348,
        "日照": 228,
        "荣昌区": 1114,
        "荣成": 497,
        "容县": 1101,
        "如东": 988,
        "如皋": 501,
        "汝城县": 1095,
        "汝阳": 966,
        "汝州": 616,
        "乳山": 499,
        "瑞安": 469,
        "瑞昌": 657,
        "瑞金": 639,
        "三河": 538,
        "三门": 845,
        "三门峡": 243,
        "三明": 208,
        "三台县": 1211,
        "三亚": 111,
        "桑植": 1113,
        "沙河": 613,
        "沙湾": 762,
        "沙县": 1158,
        "莎车县": 1077,
        "厦门": 62,
        "山丹县": 1228,
        "汕头": 117,
        "汕尾": 283,
        "鄯善县": 1120,
        "商城县": 1108,
        "商河": 1015,
        "商洛": 360,
        "商丘": 245,
        "商水县": 1055,
        "上蔡": 886,
        "上高": 804,
        "上海": 10,
        "上杭": 955,
        "上栗": 1071,
        "上林县": 1045,
        "上饶": 221,
        "上虞": 456,
        "韶关": 276,
        "韶山": 569,
        "邵东": 736,
        "邵武": 1189,
        "邵阳": 266,
        "绍兴": 187,
        "社旗": 1022,
        "射洪": 992,
        "射阳": 532,
        "涉县": 768,
        "深泽县": 1176,
        "深圳": 30,
        "深州市": 1039,
        "什邡": 953,
        "神木": 796,
        "神农架": 487,
        "沈丘": 840,
        "沈阳": 66,
        "嵊州": 530,
        "十堰": 251,
        "石岛": 907,
        "石河子": 408,
        "石家庄": 76,
        "石门": 1118,
        "石泉": 819,
        "石狮": 440,
        "石柱": 1180,
        "石嘴山": 383,
        "寿光": 495,
        "寿县": 1192,
        "舒城": 982,
        "舒兰": 669,
        "沭阳": 531,
        "双城": 1249,
        "双峰": 1062,
        "双鸭山": 171,
        "顺德": 406,
        "朔州": 133,
        "四会": 633,
        "四平": 162,
        "泗洪": 824,
        "泗水": 1017,
        "泗县": 1024,
        "泗阳": 760,
        "松原": 166,
        "松滋": 648,
        "嵩县": 965,
        "苏州": 80,
        "肃宁县": 1081,
        "宿迁": 184,
        "宿州": 201,
        "睢宁": 875,
        "睢县": 755,
        "绥德县": 1155,
        "绥化": 177,
        "绥宁县": 1240,
        "绥中": 797,
        "随州": 260,
        "遂昌": 895,
        "遂川": 1067,
        "遂宁": 308,
        "遂平": 1250,
        "塔城": 399,
        "台前": 743,
        "台山": 503,
        "台州": 191,
        "太仓": 432,
        "太谷": 790,
        "太和": 759,
        "太康县": 1054,
        "太原": 101,
        "泰安": 226,
        "泰和县": 1030,
        "泰兴": 518,
        "泰州": 183,
        "郯城": 942,
        "汤阴": 817,
        "唐河": 1136,
        "唐山": 121,
        "洮南": 666,
        "桃源": 1009,
        "腾冲": 482,
        "滕州": 549,
        "藤县": 812,
        "天津": 40,
        "天门": 578,
        "天水": 364,
        "天台": 782,
        "天长": 626,
        "田东县": 1044,
        "铁岭": 159,
        "通海县": 1132,
        "通化": 164,
        "通江县": 1215,
        "通辽": 143,
        "通许县": 1111,
        "通榆县": 1135,
        "同安": 962,
        "桐城": 673,
        "桐庐": 554,
        "桐乡": 425,
        "铜川": 352,
        "铜鼓": 1041,
        "铜梁": 947,
        "铜陵": 196,
        "铜仁": 325,
        "土默特右旗": 879,
        "吐鲁番": 389,
        "瓦房店": 967,
        "万宁": 680,
        "万荣": 1023,
        "万载": 1025,
        "万州": 428,
        "旺苍县": 1207,
        "望奎县": 1217,
        "威海": 227,
        "威宁": 1006,
        "威县": 1046,
        "微山": 897,
        "围场": 926,
        "潍坊": 224,
        "卫辉": 826,
        "尉氏县": 1109,
        "渭南": 355,
        "温岭": 457,
        "温县": 696,
        "温州": 112,
        "文昌": 607,
        "文登": 498,
        "文山": 339,
        "汶上": 898,
        "乌海": 141,
        "乌拉特前旗": 850,
        "乌兰察布": 147,
        "乌鲁木齐": 387,
        "乌苏": 747,
        "乌镇": 551,
        "无极": 1019,
        "无为": 769,
        "无锡": 52,
        "芜湖": 102,
        "芜湖县": 773,
        "吴川": 592,
        "吴江": 433,
        "吴忠": 384,
        "梧州": 291,
        "五常市": 1187,
        "武安": 449,
        "武城": 904,
        "武当山": 486,
        "武冈市": 1223,
        "武汉": 57,
        "武鸣": 995,
        "武平县": 1049,
        "武威": 365,
        "武穴": 667,
        "武夷山": 443,
        "武义": 973,
        "武陟": 697,
        "舞钢": 684,
        "舞阳": 1014,
        "婺源": 479,
        "西安": 42,
        "西华": 936,
        "西宁": 374,
        "西平": 885,
        "西双版纳": 340,
        "西塘": 560,
        "西乡": 870,
        "息县": 1248,
        "浠水": 949,
        "淅川": 1021,
        "锡林郭勒": 149,
        "霞浦": 810,
        "夏津": 728,
        "夏邑": 857,
        "仙居": 764,
        "仙桃": 412,
        "仙游县": 1149,
        "咸宁": 259,
        "咸阳": 354,
        "献县": 1082,
        "香格里拉": 484,
        "香河": 957,
        "湘潭": 264,
        "湘西": 275,
        "湘乡": 614,
        "湘阴": 525,
        "襄城县": 1057,
        "襄阳": 253,
        "襄垣": 776,
        "祥云县": 1051,
        "响水": 534,
        "项城": 580,
        "象山": 692,
        "孝昌县": 1244,
        "孝感": 256,
        "孝义": 604,
        "辛集": 543,
        "忻州": 136,
        "新安": 818,
        "新蔡": 961,
        "新昌": 903,
        "新干": 1026,
        "新化": 734,
        "新津县": 1167,
        "新乐": 892,
        "新密": 556,
        "新民": 574,
        "新宁": 1063,
        "新泰": 523,
        "新田": 1036,
        "新乡": 103,
        "新乡县": 828,
        "新野": 1137,
        "新沂": 548,
        "新余": 215,
        "新郑": 555,
        "新洲区": 1123,
        "信丰": 959,
        "信阳": 246,
        "信宜": 729,
        "邢台": 124,
        "荥阳": 557,
        "兴安盟": 148,
        "兴城": 641,
        "兴国县": 1033,
        "兴化": 517,
        "兴宁": 562,
        "兴平": 661,
        "修武": 695,
        "秀山土家族苗族自治县": 1129,
        "盱眙": 843,
        "徐闻": 853,
        "徐州": 119,
        "许昌": 241,
        "溆浦": 996,
        "宣城": 206,
        "宣威": 802,
        "薛城": 920,
        "旬阳县": 1213,
        "寻乌县": 1050,
        "雅安": 316,
        "烟台": 104,
        "鄢陵": 1058,
        "延安": 356,
        "延边": 168,
        "盐城": 181,
        "阎良": 822,
        "兖州": 453,
        "偃师": 528,
        "扬中": 559,
        "扬州": 120,
        "阳城": 770,
        "阳谷": 878,
        "阳江": 285,
        "阳泉": 130,
        "阳山县": 1159,
        "阳朔": 466,
        "杨凌": 908,
        "叶县": 784,
        "伊川": 516,
        "伊春": 172,
        "伊金霍洛旗": 901,
        "伊犁": 398,
        "伊宁": 622,
        "仪征": 522,
        "沂南": 943,
        "沂水": 940,
        "宜宾": 313,
        "宜昌": 252,
        "宜城": 625,
        "宜春": 219,
        "宜都": 656,
        "宜丰": 1027,
        "宜良县": 1218,
        "宜兴": 454,
        "宜阳": 814,
        "宜州市": 1182,
        "义马市": 1186,
        "义乌": 405,
        "易县": 803,
        "益阳": 270,
        "银川": 382,
        "应县": 1151,
        "英德": 514,
        "鹰潭": 216,
        "营口": 155,
        "营山县": 1043,
        "永安": 1047,
        "永城": 577,
        "永川": 733,
        "永登县": 1169,
        "永丰": 1069,
        "永济": 597,
        "永嘉县": 1198,
        "永康": 458,
        "永年": 763,
        "永顺县": 1099,
        "永新": 1072,
        "永兴县": 1094,
        "永州": 272,
        "攸县": 1096,
        "酉阳土家族苗族自治县": 1127,
        "于都": 958,
        "余姚": 459,
        "盂县": 1199,
        "鱼台县": 1181,
        "榆林": 358,
        "榆树市": 1160,
        "虞城": 859,
        "禹城": 608,
        "禹州": 609,
        "玉环": 693,
        "玉林": 296,
        "玉山": 876,
        "玉溪": 331,
        "沅江": 658,
        "沅陵县": 1162,
        "原平": 637,
        "原阳": 829,
        "岳阳": 267,
        "云浮": 289,
        "云阳": 778,
        "运城": 135,
        "郓城": 884,
        "枣阳": 494,
        "枣庄": 222,
        "增城": 474,
        "扎兰屯市": 1140,
        "湛江": 278,
        "张家港": 419,
        "张家界": 269,
        "张家口": 125,
        "张掖": 366,
        "章丘": 465,
        "漳平": 1048,
        "漳浦": 663,
        "漳州": 209,
        "樟树": 671,
        "长春": 116,
        "长丰县": 1100,
        "长葛": 627,
        "长乐": 463,
        "长清区": 1157,
        "长沙": 70,
        "长寿": 981,
        "长汀": 954,
        "长兴": 452,
        "长垣": 795,
        "长治": 131,
        "招远": 586,
        "昭通": 333,
        "赵县": 841,
        "肇庆": 280,
        "柘城": 858,
        "柘荣": 1196,
        "镇江": 182,
        "镇雄县": 1246,
        "正定": 757,
        "郑州": 73,
        "枝江": 654,
        "织金": 1007,
        "芷江": 997,
        "中江县": 1200,
        "中牟": 821,
        "中山": 113,
        "中卫": 386,
        "忠县": 1179,
        "钟祥": 612,
        "重庆": 45,
        "舟山": 190,
        "周口": 247,
        "周至": 985,
        "珠海": 108,
        "株洲": 263,
        "诸城": 526,
        "诸暨": 468,
        "驻马店": 248,
        "庄河": 558,
        "准格尔旗": 891,
        "涿州": 426,
        "资兴市": 1093,
        "资阳": 318,
        "淄博": 81,
        "自贡": 302,
        "邹城": 834,
        "邹平": 508,
        "遵化": 591,
        "遵义": 323,
    }
    def get_all_cities(self) -> Dict[str, int]:
        """
        获取全国城市列表（内置映射表，猫眼已下线/ajax/cities接口）
        返回: {城市名称: 城市ID}
        """
        # 优先使用内置映射表（速度快，无网络依赖）
        city_map = dict(self._CITY_MAP)
        # 可选：尝试从线上接口补充（当前接口已下线，保留框架以备将来恢复）
        # url = f"{BASE_MOBILE_URL}/cities"
        # data = self._request(self.mobile_session, url)
        # if data and "pinyinCities" in data:
        #     for group in data["pinyinCities"]:
        #         for city in group.get("cities", []):
        #             city_map[city["nm"]] = city["id"]
        return city_map
    def get_districts_by_city(self, city_id: int) -> List[dict]:
        """
        根据城市ID从猫眼filterCinemas接口拉取区县+商圈层级树
        返回: [{id, name, count, subItems: [{id, name, count}]}, ...]
        - count: 该区域影院总数
        - subItems: 商圈列表（可能为空列表）
        """
        url = f"{BASE_MOBILE_URL}/filterCinemas"
        data = self._request(self.mobile_session, url, params={"ci": city_id, "movieId": 0})
        if not data or "district" not in data:
            logger.warning(f"[BUSINESS] get_districts_by_city city_id={city_id} → 无区县数据")
            return []
        districts = data["district"].get("subItems", [])
        result = []
        for d in districts:
            # 跳过 id=-1 的"全部"占位项
            if d.get("id", -1) < 0:
                continue
            result.append({
                "id": d["id"],
                "name": d["name"],
                "count": d.get("count", 0),
                "subItems": [
                    {"id": ss["id"], "name": ss["name"], "count": ss.get("count", 0)}
                    for ss in d.get("subItems", [])
                    if ss.get("id", -1) >= 0  # 跳过 id=-1 的"全部"
                ]
            })
        logger.info(f"[BUSINESS] get_districts_by_city city_id={city_id} → {len(result)}个区县, 总计{sum(d['count'] for d in result)}家影院")
        return result

    # -------------------- 电影搜索 --------------------
    def search_movies(self, keyword: str) -> List[dict]:
        url = f"{BASE_PC_URL}/suggest"
        data = self._request(self.pc_session, url, params={"kw": keyword})
        if not data or "movies" not in data:
            logger.warning(f"[BUSINESS] search_movies kw={keyword} → 无结果")
            return []
        result = []
        for m in data["movies"]:
            result.append({
                "movie_id": m.get("id"),
                "name": m.get("nm", ""),
                "score": m.get("sc", 0),
                "release_date": m.get("rt", ""),
                "type": m.get("cat", ""),
            })
        logger.info(f"[BUSINESS] search_movies kw={keyword} → {len(result)}个结果: {[r['name'] for r in result[:5]]}")
        return result

    def get_hot_movies(self, city_id: int = 1) -> List[dict]:
        url = f"{BASE_MOBILE_URL}/movieOnInfoList"
        data = self._request(self.mobile_session, url, params={"ci": city_id, "token": ""})
        if not data or "movieList" not in data:
            logger.warning(f"[BUSINESS] get_hot_movies city_id={city_id} → 无数据")
            return []
        result = []
        for m in data["movieList"]:
            result.append({
                "movie_id": m.get("id"),
                "name": m.get("nm", ""),
                "score": m.get("sc", 0),
                "release_date": m.get("showInfo", ""),
                "type": m.get("cat", ""),
            })
        logger.info(f"[BUSINESS] get_hot_movies city_id={city_id} → {len(result)}部热映: {[r['name'] for r in result[:5]]}")
        return result

    # -------------------- 影院+排期爬取 --------------------
    def get_cinema_list(self, city_id: int, district_id: int = -1,
                        area_id: int = -1,
                        lat: float = 0, lng: float = 0,
                        offset: int = 0, limit: int = 20) -> Tuple[List[dict], int]:
        """获取城市/区县/商圈的影院列表（支持分页）

        接口: /ajax/cinemaList
        参数: ci(城市ID), districtId(区县ID, -1=全部), areaId(商圈ID, -1=全部),
              lat/lng(坐标,用于距离计算), offset/limit(分页)
        返回: (影院列表, 总数)
        - cinemaList 每次最多返回约50条，超过需翻页
        """
        url = f"{BASE_MOBILE_URL}/cinemaList"
        params = {
            "ci": city_id,
            "lat": lat, "lng": lng,
            "offset": offset, "limit": limit,
        }
        if district_id > 0:
            params["districtId"] = district_id
        if area_id > 0:
            params["areaId"] = area_id
        data = self._request(self.mobile_session, url, params=params)
        if not data or "cinemas" not in data:
            return [], 0

        total = data.get("total", len(data["cinemas"]))
        cinemas = []
        for item in data["cinemas"]:
            dist_raw = item.get("distance", 99999)
            dist_meters = 99999
            if isinstance(dist_raw, str):
                ds = str(dist_raw).strip()
                try:
                    if ds.endswith("km"):
                        dist_meters = int(float(ds.replace("km", "")) * 1000)
                    elif ds.endswith("m"):
                        dist_meters = int(float(ds.replace("m", "")))
                except (ValueError, TypeError):
                    dist_meters = 99999
            else:
                try:
                    dist_meters = int(float(dist_raw))
                except (ValueError, TypeError):
                    dist_meters = 99999
            sell_price_raw = item.get("sellPrice")
            try:
                sell_price = float(sell_price_raw) if sell_price_raw else 0
            except (ValueError, TypeError):
                sell_price = 0
            cinemas.append({
                "cinema_id": item.get("id"),
                "name": item.get("nm"),
                "address": item.get("addr"),
                "distance": dist_meters,
                "sellPrice": sell_price,
            })
        cinemas.sort(key=lambda x: x["distance"])
        logger.info(f"[BUSINESS] get_cinema_list ci={city_id} districtId={district_id} areaId={area_id} offset={offset} → {len(cinemas)}家影院 (total={total})")
        return cinemas, total

    def get_cinema_shows(self, cinema_id: int, movie_id: int,
                         cinema_name: str, cinema_addr: str,
                         distance_km: float, cinema_price: float = 0) -> List[ShowInfo]:
        """获取影院排片（自动stonefont解码）

        同一次 cinemaDetail 响应同时包含：
        - showData.movies[].shows[].plist[].sellPr → 密文
        - stone.cssSource → 字体 woff URL

        流程：下载 woff → 解析字形轮廓 → 与数字0-9基准比对 → 临时映射表 → 解码
        映射表只对本次请求有效，缓存在类变量中复用（同字体 hash 不重复下载）
        """
        url = f"{BASE_MOBILE_URL}/cinemaDetail"
        data = self._request(self.mobile_session, url,
                             params={"cinemaId": cinema_id, "movieId": movie_id})
        if not data or "showData" not in data:
            return []

        # 从 stone.cssSource 自动构建码点→数字映射（同一请求内复用）
        stonefont_map = None
        stone_data = data.get("stone", {})
        if stone_data:
            stonefont_map = self._build_stonefont_map(stone_data)
        pretty_stonefont_map = pprint.pformat(stonefont_map, indent=2, width=100)
        logger.info(f"接口完整返回：\n{pretty_stonefont_map}")
        movies = data["showData"].get("movies", [])
        if not movies:
            return []
        # pretty_text = pprint.pformat(movies, indent=2, width=100)
        # logger.info(f"接口完整返回：\n{pretty_text}")

        target_movie = None
        for m in movies:
            if m.get("id") == movie_id:
                target_movie = m
                break
        if not target_movie:
            return []

        shows = []
        for show_date in target_movie.get("shows", []):
            date_str = show_date.get("showDate", "")
            for show in show_date.get("plist", []):
                price = self._extract_price(show, cinema_price, stonefont_map)
                vip_price = self._extract_vip_price(show)
                language = show.get("lang", "") or show.get("tp", "")
                hall = show.get("th", "")
                end_time = show.get("end", "") or show.get("endAt", "")
                shows.append(ShowInfo(
                    cinema_name=cinema_name,
                    cinema_address=cinema_addr,
                    distance_km=distance_km,
                    show_date=date_str,
                    show_time=show.get("tm", ""),
                    end_time=end_time,
                    hall_name=hall,
                    language=language,
                    price=price,
                    vip_price=vip_price,
                ))
        logger.info(f"[BUSINESS] get_cinema_shows cinema_id={cinema_id} movie_id={movie_id} → {len(shows)}场排片, 票价: {sorted(set(s.price for s in shows))[:5]}")
        return shows

# ==================== stonefont 自动解码引擎 ====================
    # 猫眼 cinemaDetail 返回的 stone.cssSource 含动态字体 URL（每次请求 hash 不同）。
    # 解码流程：① 下载 woff → ② 用 fontTools 提取每个 PUA 码点的字形轮廓点集 →
    #           ③ 归一化后与 Arial 数字 0-9 基准轮廓做双向最近邻距离比对 →
    #           ④ 建立临时映射表 {码点: 数字}（同字体 hash 缓存复用）

    _stonefont_cache_url: Optional[str] = None
    _stonefont_cache_map: Optional[dict] = None
    _stonefont_cache_lock = threading.Lock()

    @classmethod
    def _build_stonefont_map(cls, stone_data: dict) -> dict:
        """从 cinemaDetail 的 stone 字段自动构建码点→数字映射

        返回 {Unicode码点(int): 数字(str)}，如 {0xE8D7: '3', 0xF1FC: '8'}
        同一字体 hash 缓存，不重复下载。
        """
        css = stone_data.get("cssSource", "")
        if not css:
            return {}

        import re
        m = re.search(r'url\("([^"]+\.woff2?)"\)', css)
        if not m:
            return {}
        font_url = m.group(1)
        if font_url.startswith("//"):
            font_url = "https:" + font_url

        with cls._stonefont_cache_lock:
            if cls._stonefont_cache_url == font_url and cls._stonefont_cache_map:
                return cls._stonefont_cache_map

        try:
            mapping = cls._stonefont_parse_woff(font_url)
        except Exception as e:
            logger.warning(f"[STONEFONT] 字体解析失败: {font_url} → {e}")
            return {}

        if mapping:
            logger.info(f"[STONEFONT] 映射 {sorted(mapping.items())}")
            with cls._stonefont_cache_lock:
                cls._stonefont_cache_url = font_url
                cls._stonefont_cache_map = mapping
        return mapping

    @classmethod
    def _stonefont_parse_woff(cls, woff_url: str) -> dict:
        """①下载 woff → ②提取 PUA 字形轮廓 → ③与 0-9 基准比对 → ④返回映射"""
        import io as _io
        from fontTools.ttLib import TTFont
        from fontTools.pens.pointPen import PointToSegmentPen
        from fontTools.pens.recordingPen import RecordingPen

        s = requests.Session()
        s.headers.update({"User-Agent": MOBILE_HEADERS.get("User-Agent", "")})
        resp = s.get(woff_url, timeout=10)
        resp.raise_for_status()

        font = TTFont(_io.BytesIO(resp.content))
        cmap = font.getBestCmap()
        pua_cps = sorted(k for k in cmap if 0xE000 <= k <= 0xF8FF)

        # 提取每个 PUA glyph 的平整化轮廓点集
        glyph_set = font.getGlyphSet()
        glyph_outlines = {}
        for cp in pua_cps:
            glyph_name = cmap[cp]
            glyph = glyph_set[glyph_name]
            try:
                recorder = RecordingPen()
                ptsp = PointToSegmentPen(recorder)
                glyph.drawPoints(ptsp)
                pts = []
                for cmd, args in recorder.value:
                    if cmd in ("moveTo", "lineTo", "curveTo", "qCurveTo"):
                        pts.extend(args)
                if pts:
                    glyph_outlines[cp] = cls._normalize_outline(pts)
            except Exception:
                pass
        font.close()

        if not glyph_outlines:
            return {}

        # 数字 0-9 和小数点基准（Arial）
        refs = cls._build_ref_outlines()
        if not refs:
            return {}

        # 逐字形匹配
        mapping = {}
        for cp, tgt in glyph_outlines.items():
            best_label, best_dist = None, float('inf')
            for label, ref in refs.items():
                d = cls._outline_distance(tgt, ref)
                if d < best_dist:
                    best_dist = d
                    best_label = str(label)
            if best_label is not None:
                mapping[cp] = best_label

        return mapping

    @staticmethod
    def _normalize_outline(pts: list) -> list:
        """归一化轮廓：重心归零 + 缩放到 [-0.5, 0.5] 方形"""
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        w, h = max(xs) - min(xs) or 1, max(ys) - min(ys) or 1
        s = max(w, h)
        return [((x - cx) / s, (y - cy) / s) for x, y in pts]

    @classmethod
    def _build_ref_outlines(cls) -> dict:
        """从系统 Arial 字体生成数字 0-9 的归一化基准轮廓库"""
        from fontTools.ttLib import TTFont
        from fontTools.pens.pointPen import PointToSegmentPen
        from fontTools.pens.recordingPen import RecordingPen

        arial_paths = [
            "C:/Windows/Fonts/arial.ttf",
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/usr/share/fonts/truetype/msttcorefonts/Arial.ttf",
        ]
        ref_font = None
        for p in arial_paths:
            try:
                ref_font = TTFont(p)
                break
            except Exception:
                continue
        if ref_font is None:
            logger.warning("[STONEFONT] 找不到 Arial 字体文件")
            return {}

        cmap = ref_font.getBestCmap()
        glyph_set = ref_font.getGlyphSet()
        refs = {}
        # 数字 0-9 + 小数点
        ref_glyphs = [(0x0030 + d, d) for d in range(10)] + [(0x002E, '.')]
        for cp, label in ref_glyphs:
            glyph_name = cmap.get(cp)
            if not glyph_name:
                continue
            glyph = glyph_set[glyph_name]
            try:
                recorder = RecordingPen()
                ptsp = PointToSegmentPen(recorder)
                glyph.drawPoints(ptsp)
                pts = []
                for cmd, args in recorder.value:
                    if cmd in ("moveTo", "lineTo", "curveTo", "qCurveTo"):
                        pts.extend(args)
                if pts:
                    refs[label] = cls._normalize_outline(pts)
            except Exception:
                pass
        ref_font.close()
        return refs

    @staticmethod
    def _outline_distance(pts_a: list, pts_b: list) -> float:
        """双向最近邻平均距离（越小越相似）"""
        if not pts_a or not pts_b:
            return float('inf')
        da = sum(min((ax - bx)**2 + (ay - by)**2
                     for bx, by in pts_b) ** 0.5
                 for ax, ay in pts_a) / len(pts_a)
        db = sum(min((ax - bx)**2 + (ay - by)**2
                     for ax, ay in pts_a) ** 0.5
                 for bx, by in pts_b) / len(pts_b)
        return (da + db) / 2

    @classmethod
    def _stonefont_decode(cls, html_str: str, mapping: dict) -> float:
        """用映射表解码 sellPr 中的 &#xNNNN; 密文

        例如 &#xe8d7;&#xe99c;.&#xf85e; → 29.1
        实体用映射表解码，普通字符（数字/小数点）直接保留。
        """
        import re
        digits = []
        pos = 0
        while pos < len(html_str):
            if html_str[pos] == '&':
                m = re.match(r'&#x([0-9a-fA-F]+);', html_str[pos:])
                if m:
                    d = mapping.get(int(m.group(1), 16))
                    if d is not None:
                        digits.append(d)
                    pos += len(m.group(0))
                    continue
            ch = html_str[pos]
            if ch.isdigit() or ch == '.':
                digits.append(ch)
            pos += 1
        try:
            return float(''.join(digits))
        except ValueError:
            return 0.0

    # ==================== 价格抽取 ====================

    @staticmethod
    def _extract_price(show: dict, cinema_price: float = 0,
                       stonefont_map: Optional[dict] = None) -> float:
        """提取原价。优先 stonefont 解码 sellPr，其次 sellPrice / 影院最低价"""
        if stonefont_map:
            for key in ("sellPr", "baseSellPrice", "discountSellPrice"):
                raw = show.get(key, "")
                if raw and isinstance(raw, str):
                    price = MaoyanNearbyCrawler._stonefont_decode(raw, stonefont_map)
                    if price > 0:
                        return price

        sp_raw = show.get("sellPrice")
        if sp_raw is not None and sp_raw != "":
            try:
                sp = float(sp_raw)
                if sp > 0:
                    return sp / 100 if sp > 100 else sp
            except (ValueError, TypeError):
                pass

        return float(cinema_price) if cinema_price > 0 else 0.0

    @staticmethod
    def _extract_vip_price(show: dict) -> float:
        """提取 vipPrice 影城卡价，纯提取不做兜底"""
        vip_raw = show.get("vipPrice")
        if vip_raw is not None and vip_raw != "":
            try:
                v = float(vip_raw)
                if v > 0:
                    return v
            except (ValueError, TypeError):
                pass
        return 0.0

    def crawl_nearby(self, city_id: int, district_id: int, movie_id: int,
                     lat: float, lng: float,
                     area_id: int = -1, max_cinemas: int = 0,
                     progress_callback=None) -> List[ShowInfo]:
        """爬取指定区域全部影院的排片

        策略：先 cinemaList 拉全量影院（自动翻页），再逐个调 cinemaDetail 取排片。
        不再做半径过滤——用户选了区县/商圈就是要看那片的全部影院。
        距离仅用于排序，就近优先。

        max_cinemas: 0=不限, >0=最多拉取N家（先按距离排序取最近N家）
        """
        logger.info(
            f"[BUSINESS] crawl_nearby START city_id={city_id} district_id={district_id} "
            f"area_id={area_id} movie_id={movie_id} lat={lat} lng={lng}"
        )

        # 分页拉取全量影院
        all_cinemas = []
        offset = 0
        page_size = 20
        while True:
            cinemas, total = self.get_cinema_list(
                city_id, district_id=district_id, area_id=area_id,
                lat=lat, lng=lng, offset=offset, limit=page_size,
            )
            if not cinemas:
                break
            all_cinemas.extend(cinemas)
            if len(all_cinemas) >= total or len(cinemas) < page_size:
                break
            offset += page_size

        if not all_cinemas:
            logger.warning("[BUSINESS] crawl_nearby → 区域无影院")
            return []

        # 按距离排序
        all_cinemas.sort(key=lambda x: x["distance"])

        # 限流（取最近N家）
        if max_cinemas > 0 and len(all_cinemas) > max_cinemas:
            all_cinemas = all_cinemas[:max_cinemas]

        logger.info(
            f"[BUSINESS] crawl_nearby → 区域共{len(all_cinemas)}家影院，"
            f"开始逐家抓排片"
        )
        all_shows = []
        total_cinema = len(all_cinemas)
        for idx, cinema in enumerate(all_cinemas):
            time.sleep(random.uniform(self.delay_min, self.delay_max))
            distance_km = round(cinema["distance"] / 1000, 2)
            shows = self.get_cinema_shows(
                cinema["cinema_id"], movie_id,
                cinema["name"], cinema["address"],
                distance_km, cinema.get("sellPrice", 0)
            )
            all_shows.extend(shows)
            if progress_callback:
                progress_callback(idx + 1, total_cinema, cinema["name"])
        logger.info(
            f"[BUSINESS] crawl_nearby DONE → 共{len(all_shows)}场排片, "
            f"均价={round(sum(s.price for s in all_shows) / len(all_shows), 1) if all_shows else 'N/A'}"
        )
        return all_shows


# ========== 拼音索引城市选择弹窗 ==========
class PinyinIndexedCityList(Toplevel):
    """带拼音首字母索引栏的城市选择弹窗"""
    def __init__(self, parent, cities: List[dict], on_select, title="选择城市"):
        super().__init__(parent)
        self.title(title)
        self.geometry("560x420")
        self.resizable(True, True)
        self.on_select = on_select
        self.cities = cities  # [{id, name, pinyin, initial, lat, lng}, ...]
        self._filtered = cities  # 搜索过滤后的列表
        self._first_visible_index = 0  # 当前列表视口中的第一个条目索引

        self._build_ui()
        self.grab_set()

    def _build_ui(self):
        # 搜索框
        search_frame = ttk.Frame(self)
        search_frame.pack(fill="x", padx=8, pady=(8, 4))
        ttk.Label(search_frame, text="搜索:").pack(side="left")
        self._search_var = tk.StringVar()
        search_entry = ttk.Entry(search_frame, textvariable=self._search_var, width=30)
        search_entry.pack(side="left", padx=5)
        search_entry.bind("<KeyRelease>", lambda e: self._on_search())
        self._search_var.trace_add("write", lambda *a: self._on_search())

        # 主内容区：左侧拼音索引 + 右侧城市列表
        main = ttk.Frame(self)
        main.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        # 左侧：拼音首字母索引栏
        self._index_frame = ttk.Frame(main, width=36)
        self._index_frame.pack(side="left", fill="y", padx=(0, 4))
        self._index_frame.pack_propagate(False)

        self._index_labels: Dict[str, tk.Label] = {}
        self._build_index_bar()

        # 右侧：城市列表（Treeview）
        list_frame = ttk.Frame(main)
        list_frame.pack(side="left", fill="both", expand=True)

        self.tree = ttk.Treeview(list_frame, columns=("name",), show="tree",
                                 selectmode="browse")
        self.tree.heading("#0", text="序号")
        self.tree.heading("name", text="城市名称")
        self.tree.column("#0", width=50, anchor="center")
        self.tree.column("name", width=200, anchor="w")

        scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self.tree.bind("<Double-1>", self._on_select)
        self.tree.bind("<Return>", self._on_select)
        # 滚动时更新首字母高亮
        self.tree.bind("<Key-Up>", lambda e: self.root.after(50, self._sync_index_highlight))
        self.tree.bind("<Key-Down>", lambda e: self.root.after(50, self._sync_index_highlight))

        self._populate_list()

    def _build_index_bar(self):
        """构建拼音首字母 A-Z 索引栏"""
        # 清除旧内容
        for child in self._index_frame.winfo_children():
            child.destroy()

        initials = []
        for code in range(ord('A'), ord('Z') + 1):
            initials.append(chr(code))

        # 统计每个首字母有多少城市（统一用小写比较）
        covered = set()
        for c in self._filtered:
            covered.add(c["initial"])  # JSON里的initial就是a-z小写

        canvas = tk.Canvas(self._index_frame, width=36, highlightthickness=0)
        canvas.pack(fill="both", expand=True)

        btn_height = 18
        total_h = len(initials) * btn_height
        start_y = max(5, (420 - total_h) // 3)

        self._index_labels.clear()
        self._covered_letters: set = covered.copy()

        for i, ch in enumerate(initials):
            y = start_y + i * btn_height
            has = ch.lower() in covered
            fg = "#0078D7" if has else "#cccccc"
            cursor = "hand2" if has else "arrow"
            btn = tk.Label(self._index_frame, text=ch, fg=fg, cursor=cursor,
                           font=("Segoe UI", 9, "bold"))
            self._index_labels[ch] = btn
            if has:
                btn.bind("<Button-1>", lambda e, letter=ch: self._jump_to_initial(letter))
            canvas.create_window(18, y + btn_height // 2, window=btn)

    def _populate_list(self):
        """填充城市列表"""
        self.tree.delete(*self.tree.get_children())
        for idx, city in enumerate(self._filtered):
            self.tree.insert("", "end", iid=str(idx),
                             text=str(idx + 1),
                             values=(city["name"],))
        self._sync_index_highlight()

    def _on_search(self):
        """搜索过滤"""
        keyword = self._search_var.get().strip().lower()
        if not keyword:
            self._filtered = self.cities
        else:
            self._filtered = [
                c for c in self.cities
                if keyword in c["name"] or keyword in c["pinyin"]
            ]
        self._populate_list()
        self._build_index_bar()  # rebuild to update coverage highlights

    def _jump_to_initial(self, letter: str):
        """跳转到指定拼音首字母"""
        lower = letter.lower()
        for idx, city in enumerate(self._filtered):
            if city["initial"] == lower:
                child_id = str(idx)
                self.tree.selection_set(child_id)
                self.tree.see(child_id)
                break
        self._sync_index_highlight()

    def _sync_index_highlight(self):
        """根据当前可见的第一个条目更新索引高亮"""
        try:
            all_children = self.tree.get_children()
            if not all_children:
                return
            top_idx = int(all_children[0])
            for child in all_children:
                bbox = self.tree.bbox(child)
                if bbox and bbox[1] >= 0:
                    top_idx = int(child)
                    break
            if 0 <= top_idx < len(self._filtered):
                init = self._filtered[top_idx]["initial"].upper()
                for ch, btn in self._index_labels.items():
                    has = ch.lower() in self._covered_letters
                    if ch == init:
                        btn.config(fg="#e74c3c", font=("Segoe UI", 9, "bold"))
                    elif has:
                        btn.config(fg="#0078D7", font=("Segoe UI", 9, "bold"))
                    else:
                        btn.config(fg="#cccccc", font=("Segoe UI", 9, "bold"))
        except Exception:
            pass

    def _on_select(self, event=None):
        """双击选中城市"""
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        city = self._filtered[idx]
        self.on_select(city)
        self.destroy()


# ========== 桌面GUI主程序 ==========
class MaoyanDesktopApp:
    def __init__(self, root):
        self.root = root
        self.root.title("猫眼附近影院票价查询")
        self.root.geometry("1020x680")
        self.root.resizable(True, True)

        self.crawler = MaoyanNearbyCrawler()
        self.city_data: List[dict] = []       # [{id, name, pinyin, initial, lat, lng}, ...]
        self.selected_city: Optional[dict] = None
        self.district_data: List[dict] = []   # filterCinemas返回的区县列表（含商圈）
        self.selected_district_id: int = -1   # 选中的区县ID, -1=全部
        self.selected_area_id: int = -1       # 选中的商圈ID, -1=全部
        self.selected_movie_id: Optional[int] = None
        self.selected_movie_name: str = ""
        self.result_shows: List[ShowInfo] = []
        self._max_cinemas: int = 0  # 0=不限, 爬取影院数上限

        self._build_ui()
        self.root.after(100, self._load_cities)

    # -------------------- UI布局 --------------------
    def _build_ui(self):
        control_frame = ttk.LabelFrame(self.root, text="查询设置", padding=10)
        control_frame.pack(fill="x", padx=10, pady=8)

        # 第一行：电影搜索
        row1 = ttk.Frame(control_frame)
        row1.pack(fill="x", pady=2)
        ttk.Label(row1, text="电影名称:").pack(side="left")
        self.movie_keyword_entry = ttk.Entry(row1, width=22)
        self.movie_keyword_entry.pack(side="left", padx=5)
        self.movie_keyword_entry.bind("<Return>", lambda e: self._search_movie())
        ttk.Button(row1, text="搜索电影", command=self._search_movie).pack(side="left", padx=3)
        ttk.Button(row1, text="查看热映", command=self._show_hot_movies).pack(side="left", padx=3)
        ttk.Label(row1, text="   已选:").pack(side="left")
        self.selected_movie_label = ttk.Label(row1, text="未选择", foreground="red")
        self.selected_movie_label.pack(side="left", padx=5)

        # 第二行：城市 + 区县/商圈 + 影院数量上限
        row2 = ttk.Frame(control_frame)
        row2.pack(fill="x", pady=6)

        ttk.Label(row2, text="城市:").pack(side="left")
        self.city_var = tk.StringVar(value="点击选择")
        self.city_btn = ttk.Button(row2, textvariable=self.city_var,
                                   command=self._open_city_picker, width=12)
        self.city_btn.pack(side="left", padx=5)

        ttk.Label(row2, text="区域:").pack(side="left", padx=(10, 0))
        self.district_var = tk.StringVar(value="请先选城市")
        self.district_btn = ttk.Button(row2, textvariable=self.district_var,
                                       command=self._open_area_picker, width=22, state="disabled")
        self.district_btn.pack(side="left", padx=5)

        ttk.Label(row2, text="影院上限:").pack(side="left", padx=(10, 0))
        self.limit_var = tk.StringVar(value="不限")
        ttk.Combobox(row2, textvariable=self.limit_var,
                     values=["不限", "5", "10", "20", "50"], width=5).pack(side="left", padx=5)
        ttk.Label(row2, text="家").pack(side="left")

        self.start_btn = ttk.Button(row2, text="开始查询票价", command=self._start_crawl)
        self.start_btn.pack(side="right")
        self.export_btn = ttk.Button(row2, text="导出CSV", command=self._export_csv, state="disabled")
        self.export_btn.pack(side="right", padx=8)

        # 进度条
        self.progress = ttk.Progressbar(control_frame, mode="determinate")
        self.progress.pack(fill="x", pady=5)
        self.status_label = ttk.Label(control_frame, text="正在加载城市数据...", foreground="gray")
        self.status_label.pack(anchor="w")

        # 结果表格
        table_frame = ttk.Frame(self.root)
        table_frame.pack(fill="both", expand=True, padx=10, pady=5)
        columns = ("date", "distance", "cinema", "address", "time", "end", "hall", "lang", "price", "vip_price")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings")
        self.tree.heading("date", text="日期")
        self.tree.heading("distance", text="距离(km)")
        self.tree.heading("cinema", text="影院名称")
        self.tree.heading("address", text="影院地址")
        self.tree.heading("time", text="开场时间")
        self.tree.heading("end", text="散场时间")
        self.tree.heading("hall", text="影厅")
        self.tree.heading("lang", text="版本")
        self.tree.heading("price", text="原价")
        self.tree.heading("vip_price", text="影城卡")

        self.tree.column("date", width=80, anchor="center")
        self.tree.column("distance", width=70, anchor="center")
        self.tree.column("cinema", width=160)
        self.tree.column("address", width=220)
        self.tree.column("time", width=80, anchor="center")
        self.tree.column("end", width=80, anchor="center")
        self.tree.column("hall", width=100)
        self.tree.column("lang", width=70, anchor="center")
        self.tree.column("price", width=70, anchor="center")
        self.tree.column("vip_price", width=70, anchor="center")

        scroll_y = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll_y.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll_y.pack(side="right", fill="y")

    # -------------------- 城市数据加载 --------------------
    def _load_cities(self):
        """加载全国城市数据（从 city_data_clean.json）"""
        try:
            self.city_data = _load_city_data()
            if self.city_data:
                self.status_label.config(
                    text=f"已加载 {len(self.city_data)} 个城市，请点击「城市」按钮选择",
                    foreground="gray"
                )
            else:
                self.status_label.config(text="城市数据加载失败，请检查 city_data_clean.json", foreground="red")
        except Exception as e:
            self.status_label.config(text=f"加载异常: {e}", foreground="red")

    def _open_city_picker(self):
        """打开拼音索引城市选择弹窗"""
        if not self.city_data:
            messagebox.showwarning("提示", "城市数据尚未加载，请稍候")
            return

        def on_city_selected(city: dict):
            self.selected_city = city
            self.city_var.set(city["name"])
            self._load_districts(city["id"])
            self.status_label.config(text=f"已选择城市: {city['name']}", foreground="gray")

        dialog = PinyinIndexedCityList(self.root, self.city_data, on_city_selected, "选择城市 — 拼音索引")
        self.root.wait_window(dialog)

    # -------------------- 区县/商圈加载 --------------------
    def _load_districts(self, city_id: int):
        """异步加载指定城市的区县+商圈层级数据"""
        self.district_var.set("加载中...")
        self.district_btn.config(state="disabled")
        self.selected_district_id = -1
        self.selected_area_id = -1

        def worker():
            try:
                districts = self.crawler.get_districts_by_city(city_id)
                self.root.after(0, lambda: self._on_districts_loaded(districts))
            except Exception:
                self.root.after(0, lambda: self.district_var.set("加载失败"))

        threading.Thread(target=worker, daemon=True).start()

    def _on_districts_loaded(self, districts: List[dict]):
        self.district_data = districts
        self.district_btn.config(state="normal")
        # 统计全部影院数
        total_cinemas = sum(d["count"] for d in districts)
        self.district_var.set(f"全部区县 ({total_cinemas}家影院)")
        self.selected_district_id = -1
        self.selected_area_id = -1

    def _open_area_picker(self):
        """弹出区县+商圈选择弹窗"""
        if not self.district_data:
            messagebox.showinfo("提示", "请先选择城市")
            return
        # 计算总影院数
        total = sum(d["count"] for d in self.district_data)
        # 构建带"全部区县"选项的完整列表
        dialog = AreaPickerDialog(
            self.root, self.district_data, total,
            on_select=lambda district_id, area_id, label: self._on_area_selected(district_id, area_id, label)
        )
        self.root.wait_window(dialog)

    def _on_area_selected(self, district_id: int, area_id: int, label: str):
        self.selected_district_id = district_id
        self.selected_area_id = area_id
        self.district_var.set(label)

    # -------------------- 电影搜索 --------------------
    def _search_movie(self):
        keyword = self.movie_keyword_entry.get().strip()
        if not keyword:
            messagebox.showwarning("提示", "请输入电影名称")
            return
        self.status_label.config(text="正在搜索电影...")

        def worker():
            try:
                movies = self.crawler.search_movies(keyword)
                self.root.after(0, lambda: self._show_movie_picker(movies, "搜索结果"))
            except Exception as e:
                self.root.after(0, lambda: messagebox.showerror("搜索失败", str(e)))
                self.root.after(0, lambda: self.status_label.config(text="就绪"))

        threading.Thread(target=worker, daemon=True).start()

    def _show_hot_movies(self):
        if not self.selected_city:
            city_id = 1  # 默认北京
        else:
            city_id = self.selected_city["id"]
        self.status_label.config(text="正在加载热映电影...")

        def worker():
            try:
                movies = self.crawler.get_hot_movies(city_id)
                self.root.after(0, lambda: self._show_movie_picker(movies, "正在热映"))
            except Exception as e:
                self.root.after(0, lambda: messagebox.showerror("加载失败", str(e)))
                self.root.after(0, lambda: self.status_label.config(text="就绪"))

        threading.Thread(target=worker, daemon=True).start()

    def _show_movie_picker(self, movies: List[dict], title: str):
        if not movies:
            messagebox.showinfo("提示", "未找到相关电影")
            return

        items = []
        for m in movies:
            items.append({
                "id": m["movie_id"],
                "name": m["name"],
                "desc": f"{m['score']}分 | {m['release_date']} | {m['type']}",
            })

        # 复用简单版 Treeview 选择框（电影列表不需要拼音索引）
        dialog = SimpleListPicker(self.root, items, self._on_movie_selected,
                                  title, columns=("name", "desc"), col_widths=(220, 300))
        self.root.wait_window(dialog)

    def _on_movie_selected(self, movie_id: int, movie_name: str):
        self.selected_movie_id = movie_id
        self.selected_movie_name = movie_name
        self.selected_movie_label.config(text=movie_name, foreground="green")

    # -------------------- 查询核心逻辑 --------------------
    def _get_current_city_id(self) -> Optional[int]:
        if self.selected_city:
            return self.selected_city["id"]
        return None

    def _start_crawl(self):
        if not self.selected_movie_id:
            messagebox.showwarning("提示", "请先选择电影")
            return
        if not self.selected_city:
            messagebox.showwarning("提示", "请先选择城市")
            return

        city_id = self.selected_city["id"]
        lat = self.selected_city.get("lat")
        lng = self.selected_city.get("lng")

        if not lat or not lng:
            messagebox.showerror("错误", f"城市「{self.selected_city['name']}」缺少坐标数据")
            return

        district_id = self.selected_district_id
        area_id = self.selected_area_id

        # 解析影院上限
        limit_str = self.limit_var.get()
        max_cinemas = 0 if limit_str == "不限" else int(limit_str)

        self.start_btn.config(state="disabled")
        self.export_btn.config(state="disabled")
        self.progress["value"] = 0
        self.status_label.config(text="正在获取影院列表...")
        self.tree.delete(*self.tree.get_children())
        self.result_shows = []

        threading.Thread(
            target=self._crawl_worker,
            args=(city_id, district_id, area_id, self.selected_movie_id, lat, lng, max_cinemas),
            daemon=True
        ).start()

    def _crawl_worker(self, city_id, district_id, area_id, movie_id, lat, lng, max_cinemas):
        def progress_cb(current, total, cinema_name):
            percent = int((current / total) * 100)
            self.root.after(0, lambda: self._update_progress(percent, f"正在爬取: {cinema_name}"))

        try:
            shows = self.crawler.crawl_nearby(
                city_id=city_id, district_id=district_id, movie_id=movie_id,
                lat=lat, lng=lng, area_id=area_id, max_cinemas=max_cinemas,
                progress_callback=progress_cb
            )
            self.result_shows = shows
            self.root.after(0, lambda: self._render_result(shows))
        except Exception as e:
            self.root.after(0, lambda: messagebox.showerror("爬取失败", str(e)))
            self.root.after(0, lambda: self._update_progress(0, "爬取失败"))
        finally:
            self.root.after(0, lambda: self.start_btn.config(state="normal"))

    def _update_progress(self, value: int, text: str):
        self.progress["value"] = value
        self.status_label.config(text=text)

    def _render_result(self, shows: List[ShowInfo]):
        for show in shows:
            self.tree.insert("", "end", values=(
                show.show_date,
                show.distance_km, show.cinema_name, show.cinema_address,
                show.show_time, show.end_time, show.hall_name,
                show.language,
                f"{show.price:.1f}" if show.price > 0 else "-",
                f"{show.vip_price:.1f}" if show.vip_price > 0 else "-",
            ))
        cinema_count = len({s.cinema_name for s in shows})
        if cinema_count == 0:
            self.status_label.config(text="当前区域未找到排片，可扩大区县范围重试")
        else:
            self.status_label.config(text=f"完成：{cinema_count} 家影院，{len(shows)} 场排片")
            self.export_btn.config(state="normal")

    def _export_csv(self):
        if not self.result_shows:
            return
        try:
            rows = []
            for s in self.result_shows:
                rows.append({
                    "日期": s.show_date,
                    "距离(km)": s.distance_km, "影院名称": s.cinema_name,
                    "影院地址": s.cinema_address, "开场时间": s.show_time,
                    "散场时间": s.end_time, "影厅": s.hall_name,
                    "版本": s.language,
                    "原价": s.price, "影城卡价": s.vip_price,
                })
            df = pd.DataFrame(rows)
            safe_name = self.selected_movie_name.replace('/', '_') if self.selected_movie_name else "movie"
            filename = f"{safe_name}_附近影院票价_{int(time.time())}.csv"
            df.to_csv(filename, index=False, encoding="utf-8-sig")
            messagebox.showinfo("成功", f"已保存为 {filename}")
        except Exception as e:
            messagebox.showerror("导出失败", str(e))


# ========== 通用简单选择弹窗（电影列表等） ==========
class SimpleListPicker(Toplevel):
    """简单的 Treeview 选择弹窗，双击选中（用于电影列表等）"""
    def __init__(self, parent, items: List[dict], on_select, title="选择",
                 columns: tuple = ("name", "desc"), col_widths: tuple = (220, 200)):
        super().__init__(parent)
        self.title(title)
        self.geometry("620x420")
        self.resizable(False, False)
        self.on_select = on_select
        self.items = items
        self.columns = columns
        self.col_widths = col_widths
        self._build_ui()
        self.grab_set()

    def _build_ui(self):
        ttk.Label(self, text="双击选中", foreground="gray").pack(pady=5)
        self.tree = ttk.Treeview(self, columns=self.columns, show="headings", selectmode="browse")
        for col, width in zip(self.columns, self.col_widths):
            self.tree.heading(col, text=col)
            self.tree.column(col, width=width, anchor="w")

        scroll = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True, padx=10, pady=5)
        scroll.pack(side="right", fill="y", pady=5)

        for item in self.items:
            values = [item.get(col, "") for col in self.columns]
            self.tree.insert("", "end", values=values, tags=(str(item.get("id")),))

        self.tree.bind("<Double-1>", self._on_double_click)
        self.tree.bind("<Return>", self._on_double_click)

    def _on_double_click(self, event):
        item = self.tree.selection()
        if not item:
            return
        item_id = int(self.tree.item(item[0], "tags")[0])
        item_name = self.tree.item(item[0], "values")[0]
        self.on_select(item_id, item_name)
        self.destroy()


# ========== 区县+商圈选择弹窗 ==========
class AreaPickerDialog(Toplevel):
    """区县+商圈两级选择弹窗，显示影院数量"""
    def __init__(self, parent, district_data: List[dict], total_cinemas: int, on_select):
        super().__init__(parent)
        self.title(f"选择区域（共{total_cinemas}家影院）")
        self.geometry("580x440")
        self.resizable(True, True)
        self.district_data = district_data
        self.on_select = on_select  # callback(district_id, area_id, label)
        self._build_ui()
        self.grab_set()

    def _build_ui(self):
        ttk.Label(self, text="点击展开区县 → 选择商圈（括号内为影院数量）",
                  foreground="gray").pack(pady=5)

        tree_frame = ttk.Frame(self)
        tree_frame.pack(fill="both", expand=True, padx=10, pady=5)

        self.tree = ttk.Treeview(tree_frame, columns=("count",), show="tree headings",
                                 selectmode="browse")
        self.tree.heading("#0", text="区域名称")
        self.tree.heading("count", text="影院数")
        self.tree.column("#0", width=380, anchor="w")
        self.tree.column("count", width=80, anchor="center")

        scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        total = sum(d["count"] for d in self.district_data)
        root_id = self.tree.insert("", "end", text="\U0001f30f 全部区县", values=(total,),
                                   open=True, tags=("root",))

        for district in self.district_data:
            d_text = f"\U0001f4cd {district['name']}"
            d_id = self.tree.insert(
                root_id, "end", text=d_text, values=(district["count"],),
                tags=("district", str(district["id"]))
            )
            for area in district.get("subItems", []):
                a_text = f"\U0001f3ec {area['name']}"
                self.tree.insert(
                    d_id, "end", text=a_text, values=(area["count"],),
                    tags=("area", str(district["id"]), str(area["id"]))
                )

        btn_frame = ttk.Frame(self)
        btn_frame.pack(fill="x", padx=10, pady=8)
        ttk.Button(btn_frame, text="确认选择", command=self._on_confirm).pack(side="right", padx=5)
        ttk.Button(btn_frame, text="取消", command=self.destroy).pack(side="right")

        self.tree.bind("<Double-1>", lambda e: self._on_confirm())

    def _on_confirm(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择区域", parent=self)
            return
        item = sel[0]
        tags = self.tree.item(item, "tags")
        text = self.tree.item(item, "text")

        if "root" in tags:
            total = sum(d["count"] for d in self.district_data)
            self.on_select(-1, -1, f"全部区县（{total}家）")
        elif "area" in tags:
            district_id = int(tags[1])
            area_id = int(tags[2])
            area_name = text.replace("\U0001f3ec ", "")
            district_name = next((d["name"] for d in self.district_data if d["id"] == district_id), "")
            self.on_select(district_id, area_id, f"{district_name} \u00b7 {area_name}")
        elif "district" in tags:
            district_id = int(tags[1])
            district_name = text.replace("\U0001f4cd ", "")
            count = next((d["count"] for d in self.district_data if d["id"] == district_id), "?")
            self.on_select(district_id, -1, f"{district_name}（{count}家）")
        self.destroy()


if __name__ == "__main__":
    try:
        root = tk.Tk()
        app = MaoyanDesktopApp(root)
        root.mainloop()
    except Exception as e:
        messagebox.showerror("程序启动失败", str(e))
