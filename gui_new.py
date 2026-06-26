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
        initials = []
        for code in range(ord('A'), ord('Z') + 1):
            initials.append(chr(code))

        # 统计每个首字母有多少城市
        covered = set()
        for c in self._filtered:
            init = c["initial"].upper()
            covered.add(init)

        # 字母按钮放在frame底部居中
        canvas = tk.Canvas(self._index_frame, width=36, highlightthickness=0)
        canvas.pack(fill="both", expand=True)

        btn_height = 18
        total_h = len(initials) * btn_height
        start_y = max(5, (420 - total_h) // 3)

        self._index_btns: Dict[str, int] = {}  # letter -> y坐标

        for i, ch in enumerate(initials):
            y = start_y + i * btn_height
            self._index_btns[ch] = y
            has = ch.lower() in covered
            fg = "#0078D7" if has else "#cccccc"
            btn = tk.Label(self._index_frame, text=ch, fg=fg, cursor="hand2" if has else "arrow",
                           font=("Segoe UI", 9, "bold"))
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
            first_visible = self.tree.get_children()
            if not first_visible:
                return
            # 找到当前视口中最顶部的可见条目
            top_idx = None
            for child in first_visible:
                bbox = self.tree.bbox(child)
                if bbox and bbox[1] >= 0:
                    top_idx = int(child)
                    break
            if top_idx is None:
                return
            if top_idx < len(self._filtered):
                init = self._filtered[top_idx]["initial"].upper()
                # 高亮当前字母
                for ch, btn in self._index_labels.items():
                    btn.config(fg="#0078D7" if ch == init else "#888888")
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
        self.district_map: Dict[str, int] = {}
        self.selected_movie_id: Optional[int] = None
        self.selected_movie_name: str = ""
        self.result_shows: List[ShowInfo] = []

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

        # 第二行：城市 + 区县 + 半径
        row2 = ttk.Frame(control_frame)
        row2.pack(fill="x", pady=6)

        ttk.Label(row2, text="城市:").pack(side="left")
        self.city_var = tk.StringVar(value="点击选择")
        self.city_btn = ttk.Button(row2, textvariable=self.city_var,
                                   command=self._open_city_picker, width=12)
        self.city_btn.pack(side="left", padx=5)

        ttk.Label(row2, text="区县:").pack(side="left", padx=(10, 0))
        self.district_var = tk.StringVar(value="请先选城市")
        self.district_combo = ttk.Combobox(
            row2, textvariable=self.district_var,
            values=[], width=10, state="disabled"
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
        self.status_label = ttk.Label(control_frame, text="正在加载城市数据...", foreground="gray")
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
        self.tree.column("address", width=240)
        self.tree.column("time", width=80, anchor="center")
        self.tree.column("end", width=80, anchor="center")
        self.tree.column("hall", width=120)
        self.tree.column("lang", width=80, anchor="center")
        self.tree.column("price", width=80, anchor="center")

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

    # -------------------- 区县加载 --------------------
    def _load_districts(self, city_id: int):
        """异步加载指定城市的区县列表"""
        self.district_var.set("加载中...")
        self.district_combo["values"] = ["加载中..."]
        self.district_combo["state"] = "disabled"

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
        self.district_combo["state"] = "readonly"
        self.district_var.set("全部区县")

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

    def _get_current_district_id(self) -> int:
        district_name = self.district_var.get()
        return self.district_map.get(district_name, -1)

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


if __name__ == "__main__":
    try:
        root = tk.Tk()
        app = MaoyanDesktopApp(root)
        root.mainloop()
    except Exception as e:
        messagebox.showerror("程序启动失败", str(e))
