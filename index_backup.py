import pprint
import time
import random
import threading
import tkinter as tk
from tkinter import ttk, messagebox, Toplevel
from typing import List, Dict, Optional
from dataclasses import dataclass

import requests
import pandas as pd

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
    show_time: str
    end_time: str
    hall_name: str
    language: str
    price: float


# ========== 高精度定位工具（多源fallback + 逆地理编码） ==========
def get_current_location() -> dict:
    """获取当前位置（城市、区县、经纬度），多源fallback + 逆地理编码反查区县"""

    # --- 第一来源：api.uomg.com（返回 city + district） ---
    try:
        resp = requests.get("https://api.uomg.com/api/ip.info", timeout=5)
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") == 1:
            info = data.get("data", {})
            loc = {
                "lat": info.get("latitude"),
                "lng": info.get("longitude"),
                "city": info.get("city", "").rstrip("市"),
                "district": info.get("district", ""),
            }
            # 如果已经有区县信息，直接返回
            if loc["district"]:
                return loc
            # 有经纬度但缺少区县，尝试逆地理编码补充
            if loc["lat"] and loc["lng"]:
                district_from_geo = _reverse_geocode_district(loc["lat"], loc["lng"])
                if district_from_geo:
                    loc["district"] = district_from_geo
                return loc
            return loc
    except Exception:
        pass

    # --- 第二来源：ip-api.com（返回城市名，无区县） ---
    try:
        resp = requests.get("http://ip-api.com/json/?lang=zh-CN", timeout=5)
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") == "success":
            lat = data.get("lat")
            lng = data.get("lon")
            district = ""
            if lat and lng:
                district = _reverse_geocode_district(lat, lng) or ""
            return {
                "lat": lat,
                "lng": lng,
                "city": data.get("city", "").rstrip("市"),
                "district": district,
            }
    except Exception:
        pass

    # --- 第三来源：whois.pconline.com.cn（国内 IP 专用） ---
    try:
        resp = requests.get("https://whois.pconline.com.cn/ipJson.jsp?json=true", timeout=5)
        resp.encoding = "gbk"
        data = resp.json()
        if data.get("ip"):
            return {
                "lat": None,
                "lng": None,
                "city": data.get("city", "").rstrip("市"),
                "district": "",
            }
    except Exception:
        pass

    return {"lat": None, "lng": None, "city": "", "district": ""}


def _reverse_geocode_district(lat: float, lng: float) -> str:
    """通过经纬度逆地理编码获取区县名称，使用免费公开 API"""
    headers = {
        "User-Agent": "MaoyanNearbyCrawler/1.0 (ticket-price-checker)",
    }
    try:
        url = (
            "https://nominatim.openstreetmap.org/reverse?"
            f"lat={lat}&lon={lng}&format=json&zoom=12&accept-language=zh-CN"
        )
        resp = requests.get(url, headers=headers, timeout=8)
        resp.raise_for_status()
        data = resp.json()
        address = data.get("address", {})
        district = (
            address.get("county") or
            address.get("city_district") or
            address.get("suburb") or
            address.get("district") or
            address.get("town") or
            ""
        )
        return district
    except Exception:
        return ""


def _fuzzy_match_name(target: str, candidate_names: list) -> str:
    """模糊匹配：精确→去后缀→子串包含→宽松子串，返回最佳候选名或空"""
    if not target or not candidate_names:
        return ""
    stripped_target = target.rstrip("市区县旗自治州市")
    # 精确匹配 & 去后缀匹配
    for name in candidate_names:
        stripped_name = name.rstrip("市区县旗自治州市")
        if name == target or stripped_name == target or stripped_name == stripped_target:
            return name
    # 子串包含匹配（target 包含在 candidate 中，或反之）
    for name in candidate_names:
        if target in name or name in target:
            return name
    # 宽松子串匹配：最短的一方长度>=2 且在另一方中出现
    for name in candidate_names:
        stripped_name = name.rstrip("市区县旗自治州市")
        if len(target) >= 2 and target in stripped_name:
            return name
        if len(stripped_name) >= 2 and stripped_name in target:
            return name
    return ""


# ========== 爬虫核心类（全接口动态数据） ==========
class MaoyanNearbyCrawler:
    def __init__(self, delay_range: tuple = (1.0, 2.0)):
        self.mobile_session = requests.Session()
        self.mobile_session.headers.update(MOBILE_HEADERS)
        self.pc_session = requests.Session()
        self.pc_session.headers.update(PC_HEADERS)
        self.delay_min, self.delay_max = delay_range

    def _request(self, session: requests.Session, url: str, params: dict = None) -> Optional[dict]:
        for attempt in range(3):
            try:
                resp = session.get(url, params=params, timeout=8)
                resp.raise_for_status()
                return resp.json()
            except Exception:
                time.sleep(1 + attempt)
        return None

    # -------------------- 官方标准接口：城市+区县 --------------------
    def get_all_cities(self) -> Dict[str, int]:
        """
        从猫眼官方接口拉取全国城市列表
        返回: {城市名称: 城市ID}
        """
        url = f"{BASE_MOBILE_URL}/cities"
        data = self._request(self.mobile_session, url)
        if not data or "pinyinCities" not in data:
            return {}

        city_map = {}
        for group in data["pinyinCities"]:
            for city in group.get("cities", []):
                city_map[city["nm"]] = city["id"]
        return city_map

    def get_districts_by_city(self, city_id: int) -> Dict[str, int]:
        """
        根据城市ID从猫眼官方接口拉取对应区县列表
        返回: {区县名称: 区县ID}
        """
        url = f"{BASE_MOBILE_URL}/filterInfo"
        data = self._request(self.mobile_session, url, params={"ci": city_id})
        if not data or "data" not in data:
            return {"全部区县": -1}

        districts = data["data"].get("districts", [])
        district_map = {"全部区县": -1}
        for d in districts:
            district_map[d["nm"]] = d["id"]
        return district_map

    # -------------------- 电影搜索 --------------------
    def search_movies(self, keyword: str) -> List[dict]:
        url = f"{BASE_PC_URL}/suggest"
        data = self._request(self.pc_session, url, params={"kw": keyword})
        if not data or "movies" not in data:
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
        return result

    def get_hot_movies(self, city_id: int = 1) -> List[dict]:
        url = f"{BASE_MOBILE_URL}/movieOnInfoList"
        data = self._request(self.mobile_session, url, params={"ci": city_id, "token": ""})
        if not data or "movieList" not in data:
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
        return result

    # -------------------- 影院+排期爬取 --------------------
    def get_cinema_list(self, city_id: int, district_id: int, movie_id: int,
                        lat: float, lng: float) -> List[dict]:
        url = f"{BASE_MOBILE_URL}/filterCinemas"
        params = {
            "ci": city_id,
            "districtId": district_id,
            "movieId": movie_id,
            "lat": lat,
            "lng": lng,
            "lineId": -1,
            "hallType": -1,
            "brandId": -1,
            "serviceId": -1,
            "areaId": -1,
            "stationId": -1,
            "item": "",
            "updateShowDay": "true",
        }
        data = self._request(self.mobile_session, url, params=params)
        if not data or "cinemas" not in data:
            return []

        cinemas = []
        for item in data["cinemas"]:
            cinemas.append({
                "cinema_id": item.get("id"),
                "name": item.get("nm"),
                "address": item.get("addr"),
                "distance": item.get("distance", 99999),
            })
        cinemas.sort(key=lambda x: x["distance"])
        return cinemas

    def get_cinema_shows(self, cinema_id: int, movie_id: int,
                         cinema_name: str, cinema_addr: str,
                         distance_km: float) -> List[ShowInfo]:
        url = f"{BASE_MOBILE_URL}/cinemaDetail"
        data = self._request(self.mobile_session, url, params={"cinemaId": cinema_id, "movieId": movie_id})
        if not data or "data" not in data:
            return []

        show_dates = data["data"].get("shows", [])
        if not show_dates:
            return []
        today_shows = show_dates[0].get("plist", [])
        pprint.pprint(today_shows)

        shows = []
        for show in today_shows:
            price = show.get("sellPrice", 0) / 100 if show.get("sellPrice") else 0
            shows.append(ShowInfo(
                cinema_name=cinema_name,
                cinema_address=cinema_addr,
                distance_km=distance_km,
                show_time=show.get("tm", ""),
                end_time=show.get("endAt", ""),
                hall_name=show.get("th", ""),
                language=show.get("tp", ""),
                price=price,
            ))
        return shows

    def crawl_nearby(self, city_id: int, district_id: int, movie_id: int,
                     lat: float, lng: float,
                     radius_km: int = 3,
                     progress_callback=None) -> List[ShowInfo]:
        cinemas = self.get_cinema_list(city_id, district_id, movie_id, lat, lng)
        if not cinemas:
            return []

        nearby_cinemas = [c for c in cinemas if c["distance"] <= radius_km * 1000]
        total = len(nearby_cinemas)
        if total == 0:
            return []

        all_shows = []
        for idx, cinema in enumerate(nearby_cinemas):
            time.sleep(random.uniform(self.delay_min, self.delay_max))
            distance_km = round(cinema["distance"] / 1000, 2)
            shows = self.get_cinema_shows(
                cinema["cinema_id"], movie_id,
                cinema["name"], cinema["address"],
                distance_km
            )
            all_shows.extend(shows)
            if progress_callback:
                progress_callback(idx + 1, total, cinema["name"])
        return all_shows


# ========== 通用选择弹窗 ==========
class ListSelectDialog(Toplevel):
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
        self.tree = ttk.Treeview(self, columns=self.columns, show="headings")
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

    def _on_double_click(self, event):
        item = self.tree.selection()
        if not item:
            return
        item_id = int(self.tree.item(item[0], "tags")[0])
        item_name = self.tree.item(item[0], "values")[0]
        self.on_select(item_id, item_name)
        self.destroy()


# ========== 桌面GUI主程序 ==========
class MaoyanDesktopApp:
    def __init__(self, root):
        self.root = root
        self.root.title("猫眼附近影院票价查询（官方标准数据版）")
        self.root.geometry("1020x680")
        self.root.resizable(True, True)

        self.crawler = MaoyanNearbyCrawler()
        self.current_location = {"lat": None, "lng": None, "city": "", "district": ""}
        self.city_map: Dict[str, int] = {}
        self.district_map: Dict[str, int] = {}
        self.selected_movie_id: Optional[int] = None
        self.selected_movie_name: str = ""
        self.result_shows: List[ShowInfo] = []
        # 标记各阶段是否就绪，用于解决竞态条件
        self._location_ready = False
        self._cities_ready = False
        self._auto_matched_city = False
        self._auto_matched_district = False

        self._build_ui()
        self.root.after(100, self._load_cities_async)
        self.root.after(100, lambda: threading.Thread(target=self._auto_locate, daemon=True).start())

    def _build_ui(self):
        control_frame = ttk.LabelFrame(self.root, text="查询设置", padding=10)
        control_frame.pack(fill="x", padx=10, pady=8)

        # 第一行：电影搜索
        row1 = ttk.Frame(control_frame)
        row1.pack(fill="x", pady=2)
        ttk.Label(row1, text="电影名称:").pack(side="left")
        self.movie_keyword_entry = ttk.Entry(row1, width=22)
        self.movie_keyword_entry.pack(side="left", padx=5)
        ttk.Button(row1, text="搜索电影", command=self._search_movie).pack(side="left", padx=3)
        ttk.Button(row1, text="查看热映", command=self._show_hot_movies).pack(side="left", padx=3)
        ttk.Label(row1, text="   已选:").pack(side="left")
        self.selected_movie_label = ttk.Label(row1, text="未选择", foreground="red")
        self.selected_movie_label.pack(side="left", padx=5)

        # 第二行：位置 + 行政区 + 半径
        row2 = ttk.Frame(control_frame)
        row2.pack(fill="x", pady=6)
        ttk.Label(row2, text="当前位置:").pack(side="left")
        self.location_label = ttk.Label(row2, text="定位中...", foreground="gray")
        self.location_label.pack(side="left", padx=5)
        ttk.Button(row2, text="刷新定位", command=self._refresh_location).pack(side="left", padx=10)

        ttk.Label(row2, text="城市:").pack(side="left", padx=(20, 0))
        self.city_var = tk.StringVar(value="加载中...")
        self.city_combo = ttk.Combobox(
            row2, textvariable=self.city_var,
            values=[], width=10, state="readonly"
        )
        self.city_combo.pack(side="left", padx=5)
        self.city_combo.bind("<<ComboboxSelected>>", self._on_city_change)

        ttk.Label(row2, text="区县:").pack(side="left", padx=(10, 0))
        self.district_var = tk.StringVar(value="全部区县")
        self.district_combo = ttk.Combobox(
            row2, textvariable=self.district_var,
            values=["全部区县"], width=10, state="readonly"
        )
        self.district_combo.pack(side="left", padx=5)

        ttk.Label(row2, text="半径:").pack(side="left", padx=(10, 0))
        self.radius_var = tk.StringVar(value="3")
        ttk.Combobox(row2, textvariable=self.radius_var,
                     values=["1", "3", "5", "10", "20"], width=5).pack(side="left", padx=5)
        ttk.Label(row2, text="公里").pack(side="left")

        self.start_btn = ttk.Button(row2, text="开始查询票价", command=self._start_crawl)
        self.start_btn.pack(side="right")
        self.export_btn = ttk.Button(row2, text="导出CSV", command=self._export_csv, state="disabled")
        self.export_btn.pack(side="right", padx=8)

        # 进度条
        self.progress = ttk.Progressbar(control_frame, mode="determinate")
        self.progress.pack(fill="x", pady=5)
        self.status_label = ttk.Label(control_frame, text="就绪", foreground="gray")
        self.status_label.pack(anchor="w")

        # 结果表格
        table_frame = ttk.Frame(self.root)
        table_frame.pack(fill="both", expand=True, padx=10, pady=5)
        columns = ("distance", "cinema", "address", "time", "end", "hall", "lang", "price")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings")
        self.tree.heading("distance", text="距离(km)")
        self.tree.heading("cinema", text="影院名称")
        self.tree.heading("address", text="影院地址")
        self.tree.heading("time", text="开场时间")
        self.tree.heading("end", text="散场时间")
        self.tree.heading("hall", text="影厅")
        self.tree.heading("lang", text="版本")
        self.tree.heading("price", text="票价(元)")

        self.tree.column("distance", width=70, anchor="center")
        self.tree.column("cinema", width=180)
        self.tree.column("address", width=260)
        self.tree.column("time", width=80, anchor="center")
        self.tree.column("end", width=80, anchor="center")
        self.tree.column("hall", width=120)
        self.tree.column("lang", width=80, anchor="center")
        self.tree.column("price", width=80, anchor="center")

        scroll_y = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll_y.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll_y.pack(side="right", fill="y")

    # -------------------- 动态加载城市/区县 --------------------
    def _load_cities_async(self):
        """异步加载全国城市列表"""
        def worker():
            try:
                cities = self.crawler.get_all_cities()
                self.root.after(0, lambda: self._on_cities_loaded(cities))
            except Exception as e:
                self.root.after(0, lambda: messagebox.showerror("加载失败", f"城市列表加载失败：{str(e)}"))
                self.root.after(0, lambda: self.city_var.set("加载失败"))
        threading.Thread(target=worker, daemon=True).start()

    def _on_cities_loaded(self, city_map: Dict[str, int]):
        self.city_map = city_map
        city_names = sorted(city_map.keys())
        self.city_combo["values"] = city_names
        self.city_var.set("请选择城市")
        self._cities_ready = True
        self._try_auto_match_city()

    def _on_city_change(self, event):
        """切换城市时动态加载对应区县"""
        city_name = self.city_var.get()
        city_id = self.city_map.get(city_name)
        if not city_id:
            return

        self.district_var.set("加载中...")
        self.district_combo["values"] = ["加载中..."]

        def worker():
            try:
                districts = self.crawler.get_districts_by_city(city_id)
                self.root.after(0, lambda: self._on_districts_loaded(districts))
            except Exception:
                self.root.after(0, lambda: self.district_var.set("加载失败"))
        threading.Thread(target=worker, daemon=True).start()

    def _on_districts_loaded(self, district_map: Dict[str, int]):
        self.district_map = district_map
        self.district_combo["values"] = list(district_map.keys())
        self.district_var.set("全部区县")
        self._try_auto_match_district()

    # -------------------- 定位与匹配 --------------------
    def _auto_locate(self):
        loc = get_current_location()
        self.current_location = loc
        self._location_ready = True
        self.root.after(0, self._update_location_label)
        self.root.after(0, self._try_auto_match_city)
        self.root.after(0, self._try_auto_match_district)

    def _refresh_location(self):
        self._location_ready = False
        self._auto_matched_city = False
        self._auto_matched_district = False
        self.location_label.config(text="重新定位中...", foreground="gray")
        threading.Thread(target=self._auto_locate, daemon=True).start()

    def _update_location_label(self):
        city = self.current_location.get("city", "未知")
        district = self.current_location.get("district", "")
        lat = self.current_location.get("lat")
        lng = self.current_location.get("lng")

        if lat and lng:
            district_part = f" {district}" if district else ""
            display = f"{city}{district_part} ({lat:.4f}, {lng:.4f})"
            if self._auto_matched_city and self._auto_matched_district:
                display += " [已自动匹配]"
            self.location_label.config(text=display, foreground="black")
        else:
            self.location_label.config(text="定位失败，请手动选择", foreground="red")

    def _try_auto_match_city(self):
        """尝试自动匹配城市（当城市列表和定位都就绪时）"""
        if self._auto_matched_city:
            return
        if not self._cities_ready or not self._location_ready:
            return
        if not self.city_map:
            return

        loc_city = self.current_location.get("city", "")
        if not loc_city:
            return

        city_names = list(self.city_map.keys())
        matched = _fuzzy_match_name(loc_city, city_names)
        if matched:
            self.city_var.set(matched)
            self._auto_matched_city = True
            self._on_city_change(None)
            self.status_label.config(text=f"已自动匹配城市: {matched}", foreground="green")

    def _try_auto_match_district(self):
        """尝试自动匹配区县（当区县列表和定位都就绪时）"""
        if self._auto_matched_district:
            return
        if not self._location_ready:
            return
        if not self.district_map:
            return

        loc_district = self.current_location.get("district", "")
        if not loc_district:
            # 没有区县信息，保持"全部区县"，也算完成匹配
            self._auto_matched_district = True
            if self._auto_matched_city:
                self.status_label.config(text="已完成自动定位（未获取到精确区县，使用全部区县）", foreground="gray")
            return

        district_names = list(self.district_map.keys())
        matched = _fuzzy_match_name(loc_district, district_names)
        if matched:
            self.district_var.set(matched)
            self._auto_matched_district = True
            self._update_location_label()
            if self._auto_matched_city:
                self.status_label.config(text=f"已自动匹配区县: {matched}", foreground="green")
        else:
            # 匹配失败，保持"全部区县"
            self._auto_matched_district = True
            if self._auto_matched_city:
                self.status_label.config(
                    text=f"自动定位完成，未匹配到区县\"{loc_district}\"，使用全部区县",
                    foreground="gray"
                )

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
                self.root.after(0, lambda: self._show_movie_list(movies, "搜索结果"))
            except Exception as e:
                self.root.after(0, lambda: messagebox.showerror("搜索失败", str(e)))
            finally:
                self.root.after(0, lambda: self.status_label.config(text="就绪"))
        threading.Thread(target=worker, daemon=True).start()

    def _show_hot_movies(self):
        city_id = self._get_current_city_id() or 1
        self.status_label.config(text="正在加载热映电影...")
        def worker():
            try:
                movies = self.crawler.get_hot_movies(city_id)
                self.root.after(0, lambda: self._show_movie_list(movies, "正在热映"))
            except Exception as e:
                self.root.after(0, lambda: messagebox.showerror("加载失败", str(e)))
            finally:
                self.root.after(0, lambda: self.status_label.config(text="就绪"))
        threading.Thread(target=worker, daemon=True).start()

    def _show_movie_list(self, movies: List[dict], title: str):
        if not movies:
            messagebox.showinfo("提示", "未找到相关电影")
            return
        items = [{"id": m["movie_id"], "name": m["name"], "desc": f"{m['score']}分 | {m['release_date']} | {m['type']}"} for m in movies]
        dialog = ListSelectDialog(self.root, items, self._on_movie_selected, title,
                                  columns=("name", "desc"), col_widths=(220, 300))
        self.root.wait_window(dialog)

    def _on_movie_selected(self, movie_id: int, movie_name: str):
        self.selected_movie_id = movie_id
        self.selected_movie_name = movie_name
        self.selected_movie_label.config(text=movie_name, foreground="green")

    # -------------------- 查询核心逻辑 --------------------
    def _get_current_city_id(self) -> Optional[int]:
        city_name = self.city_var.get()
        return self.city_map.get(city_name)

    def _get_current_district_id(self) -> int:
        district_name = self.district_var.get()
        return self.district_map.get(district_name, -1)

    def _start_crawl(self):
        if not self.selected_movie_id:
            messagebox.showwarning("提示", "请先选择电影")
            return

        city_id = self._get_current_city_id()
        if not city_id:
            messagebox.showerror("错误", "请选择有效的城市")
            return

        lat = self.current_location.get("lat")
        lng = self.current_location.get("lng")
        if not lat or not lng:
            messagebox.showerror("错误", "无法获取坐标，请检查网络")
            return

        district_id = self._get_current_district_id()
        radius = int(self.radius_var.get())

        self.start_btn.config(state="disabled")
        self.export_btn.config(state="disabled")
        self.progress["value"] = 0
        self.status_label.config(text="正在获取影院列表...")
        self.tree.delete(*self.tree.get_children())
        self.result_shows = []

        threading.Thread(
            target=self._crawl_worker,
            args=(city_id, district_id, self.selected_movie_id, lat, lng, radius),
            daemon=True
        ).start()

    def _crawl_worker(self, city_id, district_id, movie_id, lat, lng, radius):
        def progress_cb(current, total, cinema_name):
            percent = int((current / total) * 100)
            self.root.after(0, lambda: self._update_progress(percent, f"正在爬取: {cinema_name}"))
        try:
            shows = self.crawler.crawl_nearby(
                city_id=city_id, district_id=district_id, movie_id=movie_id,
                lat=lat, lng=lng, radius_km=radius,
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
                show.distance_km, show.cinema_name, show.cinema_address,
                show.show_time, show.end_time, show.hall_name,
                show.language, f"{show.price:.1f}"
            ))
        cinema_count = len({s.cinema_name for s in shows})
        if cinema_count == 0:
            self.status_label.config(text="当前范围内未找到排片，可调大半径或切换区县")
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
                    "距离(km)": s.distance_km, "影院名称": s.cinema_name,
                    "影院地址": s.cinema_address, "开场时间": s.show_time,
                    "散场时间": s.end_time, "影厅": s.hall_name,
                    "版本": s.language, "票价(元)": s.price,
                })
            df = pd.DataFrame(rows)
            safe_name = self.selected_movie_name.replace('/', '_') if self.selected_movie_name else "movie"
            filename = f"{safe_name}_附近影院票价_{int(time.time())}.csv"
            df.to_csv(filename, index=False, encoding="utf-8-sig")
            messagebox.showinfo("成功", f"已保存为 {filename}")
        except Exception as e:
            messagebox.showerror("导出失败", str(e))


if __name__ == "__main__":
    try:
        root = tk.Tk()
        app = MaoyanDesktopApp(root)
        root.mainloop()
    except Exception as e:
        messagebox.showerror("程序启动失败", str(e))