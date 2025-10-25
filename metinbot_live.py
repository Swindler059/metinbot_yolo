# metinbot_live.py
import os, time, json, threading
import numpy as np
import cv2
import mss
import pydirectinput
import customtkinter as ctk
from PIL import Image, ImageTk
from ultralytics import YOLO

# =============== YOLLAR =================
YOLO_WEIGHTS = r"C:\Users\Administrator\Desktop\metinbot_yolo\runs\detect\train\weights\best.pt"
HP_TEMPLATE  = r"C:\Users\Administrator\Desktop\metinbot_yolo\hp.png"

# =============== SABİTLER ===============
SETTINGS_FILE = "settings.json"
PREVIEW_W = 220            # yan yana iki önizleme için uygun genişlik
PREVIEW_H = 160
HP_TM_THRESH = 0.80
STONE_CLICK_DELAY = 1.0
CLICK_COOLDOWN = 0.8

# =============== GLOBAL =================
pydirectinput.FAILSAFE = False
model = YOLO(YOLO_WEIGHTS)
hp_tpl = cv2.imread(HP_TEMPLATE, cv2.IMREAD_COLOR)
if hp_tpl is None:
    raise RuntimeError("HP şablonu (hp.png) bulunamadı. HP_TEMPLATE yolunu kontrol et.")
hp_h, hp_w = hp_tpl.shape[:2]

DEFAULT_SETTINGS = {
    "conf": 0.45,
    "fps_limit": 30,
    "press_E": True, "press_W": True,
    "press_E_time": 2, "press_W_time": 2,
    "horse_key": "F1",
}

def load_settings():
    if os.path.exists(SETTINGS_FILE):
        try:
            data = json.load(open(SETTINGS_FILE, "r"))
            for k, v in DEFAULT_SETTINGS.items():
                if k not in data: data[k] = v
            return data
        except:
            pass
    return DEFAULT_SETTINGS.copy()

def save_settings():
    with open(SETTINGS_FILE, "w") as f:
        json.dump(settings, f, indent=4)

settings = load_settings()

# -------- Win32 yardımcıları --------
try:
    import win32gui
    WIN32 = True
except:
    WIN32 = False

def list_windows():
    if not WIN32: return []
    wins = []
    def cb(hwnd, lparam):
        try:
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd)
                if title.strip():
                    wins.append((hwnd, title))
        except: pass
    win32gui.EnumWindows(cb, None)
    return wins

def get_rect(hwnd):
    if not WIN32: return None
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    return {"left": int(l), "top": int(t), "width": int(r-l), "height": int(b-t)}

def grab_frame(rect):
    with mss.mss() as sct:
        mon = {"left": rect["left"], "top": rect["top"], "width": rect["width"], "height": rect["height"]}
        img = np.array(sct.grab(mon))
        return img[:, :, :3][:, :, ::-1]  # BGR

# --------- HP kontrol & YOLO ----------
def hp_visible(frame):
    res = cv2.matchTemplate(frame, hp_tpl, cv2.TM_CCOEFF_NORMED)
    return float(res.max()) >= HP_TM_THRESH

def detect_stone_center(frame, conf):
    res = model.predict(frame, conf=conf, verbose=False)
    bxs = res[0].boxes
    if bxs is None or len(bxs) == 0:
        return None
    for xyxy, cls_id in zip(bxs.xyxy.cpu().numpy(), bxs.cls.cpu().numpy()):
        name = model.names[int(cls_id)]
        if "stone" in name.lower():
            x1, y1, x2, y2 = map(int, xyxy)
            return (x1+x2)//2, (y1+y2)//2
    return None

def draw_stones(frame, conf):
    """Önizleme için sarı kutular."""
    res = model.predict(frame, conf=conf, verbose=False)
    bxs = res[0].boxes
    if bxs is None or len(bxs) == 0:
        return frame
    out = frame.copy()
    for xyxy, cls_id in zip(bxs.xyxy.cpu().numpy(), bxs.cls.cpu().numpy()):
        name = model.names[int(cls_id)]
        if "stone" in name.lower():
            x1, y1, x2, y2 = map(int, xyxy)
            cv2.rectangle(out, (x1, y1), (x2, y2), (0, 255, 255), 2)  # sarı
    return out

# ------------ Pencere SLOT -------------
class WindowSlot:
    def __init__(self, tag):
        self.tag = tag
        self.hwnd = None
        self.rect = None
        self.last_hp = False
        self.last_click = 0
        # UI elemanları:
        self.preview_lbl = None
        self.fps_lbl = None
        self._tk_img = None
        # FPS sayaç
        self._fps_cnt = 0
        self._fps_ts = time.time()

    def valid(self): return self.rect is not None

w1, w2 = WindowSlot("1.Client"), WindowSlot("2.Client")
running = False
active_label = None
log_box = None
conf_slider = None
ui_root = None
current_window = 1

def log(msg):
    ts = time.strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line)
    if log_box:
        log_box.configure(state="normal")
        log_box.insert("end", line + "\n")
        log_box.see("end")
        log_box.configure(state="disabled")

# ---------- Önizleme Thread'i ----------
def preview_loop(ws: WindowSlot):
    while True:
        time.sleep(0.01)
        if not ws.valid(): continue
        try:
            frame = grab_frame(ws.rect)
        except:
            continue
        # YOLO kutuları (sarı)
        conf = float(conf_slider.get()) if conf_slider else settings["conf"]
        vis = draw_stones(frame, conf=conf)

        # boyutlandır
        vis_rgb = cv2.cvtColor(vis, cv2.COLOR_BGR2RGB)
        vis_rgb = cv2.resize(vis_rgb, (PREVIEW_W, PREVIEW_H), interpolation=cv2.INTER_AREA)
        ws._tk_img = ImageTk.PhotoImage(Image.fromarray(vis_rgb))
        ws.preview_lbl.configure(image=ws._tk_img)

        ws._fps_cnt += 1
        if time.time() - ws._fps_ts >= 1.0:
            ws.fps_lbl.configure(text=f"FPS: {ws._fps_cnt}")
            ws._fps_cnt = 0
            ws._fps_ts = time.time()

# --------------- İşçi -------------------
def worker():
    global running, current_window
    while running:
        time.sleep(0.01)
        act_ws = w1 if current_window == 1 else w2
        oth_ws = w2 if current_window == 1 else w1
        if not act_ws.valid():
            current_window = 2 if current_window == 1 else 1
            continue

        try:
            frame = grab_frame(act_ws.rect)
        except:
            current_window = 2 if current_window == 1 else 1
            continue

        hp_now = hp_visible(frame)
        act_ws.last_hp = hp_now

        conf = float(conf_slider.get()) if conf_slider else settings["conf"]
        center = detect_stone_center(frame, conf)

        if center and not hp_now and (time.time() - act_ws.last_click) > CLICK_COOLDOWN:
            x, y = center
            gx = act_ws.rect["left"] + x
            gy = act_ws.rect["top"] + y
            log(f"{act_ws.tag}: metin bulundu → {STONE_CLICK_DELAY:.1f}s bekleniyor…")
            time.sleep(STONE_CLICK_DELAY)
            pydirectinput.click(gx, gy)
            # at becerisi tuşu
            if settings.get("horse_key") and settings["horse_key"] != "None":
                pydirectinput.press(settings["horse_key"])
            act_ws.last_click = time.time()
            # diğeri beklemesin; hemen diğer pencereye geç
            current_window = 2 if current_window == 1 else 1
            active_label.configure(text=f"Aktif: {(w1 if current_window==1 else w2).tag}")
            continue

        # Arayışta E/W basma
        if not center:
            if settings["press_E"]:
                pydirectinput.keyDown('e'); time.sleep(settings["press_E_time"]); pydirectinput.keyUp('e')
            if settings["press_W"]:
                pydirectinput.keyDown('w'); time.sleep(settings["press_W_time"]); pydirectinput.keyUp('w')

# -------------- GUI ---------------------
def select_window(combo, ws):
    val = combo.get()
    if "|" not in val: return
    hwnd = int(val.split("|")[0].strip())
    ws.hwnd = hwnd
    ws.rect = get_rect(hwnd)
    log(f"{ws.tag} seçildi: {val}")
    # önizleme başlat
    threading.Thread(target=preview_loop, args=(ws,), daemon=True).start()

def open_key_capture():
    """At Becerisi tuşu atamak için küçük modal pencere."""
    top = ctk.CTkToplevel(ui_root)
    top.title("Tuş Ata")
    top.geometry("260x90+100+100")
    ctk.CTkLabel(top, text="Bir tuşa basın (ESC → temizler)").pack(pady=10)

    def on_key(e):
        key = e.keysym.upper()
        if key == "ESC":
            settings["horse_key"] = "None"
        else:
            # Örn: F1, F2, A, 1 gibi
            settings["horse_key"] = key
        save_settings()
        horse_val.configure(text=f"Mevcut: {settings['horse_key']}")
        top.destroy()

    # fokus kapmasın diye grab
    top.grab_set()
    top.bind("<Key>", on_key)

def build_gui():
    global ui_root, log_box, active_label, conf_slider

    ctk.set_appearance_mode("dark")
    ui_root = ctk.CTk()
    ui_root.geometry("540x720")
    ui_root.title("RespawnBros Bot (Dual)")

    tab = ctk.CTkTabview(ui_root, width=520, height=680)
    tab.pack(fill="both", expand=True, padx=8, pady=8)
    main_tab = tab.add("Ana Panel")
    skill_tab = tab.add("At Becerisi")
    settings_tab = tab.add("Ayarlar")

    # ---------- ANA PANEL ----------
    head = ctk.CTkLabel(main_tab, text="MetinBot YOLO", font=("Segoe UI", 18, "bold"))
    head.pack(pady=(8, 6))

    # pencere seçimleri
    win_list = [f"{h} | {t}" for h,t in list_windows()]
    row = ctk.CTkFrame(main_tab); row.pack(pady=4)
    ctk.CTkLabel(row, text="1.Client:", width=80, anchor="e").pack(side="left", padx=(0,6))
    cb1 = ctk.CTkComboBox(row, values=win_list, width=320, state="readonly"); cb1.pack(side="left")
    ctk.CTkButton(row, text="Seç", width=60, command=lambda: select_window(cb1, w1)).pack(side="left", padx=6)

    row2 = ctk.CTkFrame(main_tab); row2.pack(pady=4)
    ctk.CTkLabel(row2, text="2.Client:", width=80, anchor="e").pack(side="left", padx=(0,6))
    cb2 = ctk.CTkComboBox(row2, values=win_list, width=320, state="readonly"); cb2.pack(side="left")
    ctk.CTkButton(row2, text="Seç", width=60, command=lambda: select_window(cb2, w2)).pack(side="left", padx=6)

    # Başlat/Durdur
    btns = ctk.CTkFrame(main_tab); btns.pack(pady=6)
    def start():
        global running
        if running: return
        running = True
        threading.Thread(target=worker, daemon=True).start()
        log("Bot başlatıldı.")
    def stop():
        global running
        running = False
        log("Bot durduruldu.")
    ctk.CTkButton(btns, text="🟢 Başlat", command=start, width=120).pack(side="left", padx=5)
    ctk.CTkButton(btns, text="⛔ Durdur", command=stop,  width=120).pack(side="left", padx=5)

    active_row = ctk.CTkFrame(main_tab); active_row.pack(pady=(0,6))
    ctk.CTkLabel(active_row, text="Aktif pencere:").pack(side="left", padx=4)
    active_label = ctk.CTkLabel(active_row, text="-", text_color="#00ff99")
    active_label.pack(side="left")

    # Confidence slider
    conf_row = ctk.CTkFrame(main_tab); conf_row.pack(pady=6)
    ctk.CTkLabel(conf_row, text="Confidence:").pack(side="left", padx=(0,6))
    conf_slider = ctk.CTkSlider(conf_row, from_=0.25, to=0.85, width=260)
    conf_slider.set(settings.get("conf", 0.45))
    conf_slider.pack(side="left")
    conf_val_lbl = ctk.CTkLabel(conf_row, text=f"{conf_slider.get():.2f}")
    conf_val_lbl.pack(side="left", padx=6)
    def on_conf(v):
        settings["conf"] = float(v); conf_val_lbl.configure(text=f"{float(v):.2f}"); save_settings()
    conf_slider.configure(command=on_conf)

    # Önizlemeleri yan yana
    previews = ctk.CTkFrame(main_tab); previews.pack(pady=8)
    left_col  = ctk.CTkFrame(previews); left_col.pack(side="left", padx=6)
    right_col = ctk.CTkFrame(previews); right_col.pack(side="left", padx=6)

    # 1. pencere
    ctk.CTkLabel(left_col, text="1.Client Önizleme").pack()
    w1.preview_lbl = ctk.CTkLabel(left_col, width=PREVIEW_W, height=PREVIEW_H, text="")
    w1.preview_lbl.pack(pady=4)
    w1.fps_lbl = ctk.CTkLabel(left_col, text="FPS: 0"); w1.fps_lbl.pack()

    # 2. pencere
    ctk.CTkLabel(right_col, text="2.Client Önizleme").pack()
    w2.preview_lbl = ctk.CTkLabel(right_col, width=PREVIEW_W, height=PREVIEW_H, text="")
    w2.preview_lbl.pack(pady=4)
    w2.fps_lbl = ctk.CTkLabel(right_col, text="FPS: 0"); w2.fps_lbl.pack()

    # Log
    ctk.CTkLabel(main_tab, text="Log").pack(pady=(6,2))
    global log_box
    log_box = ctk.CTkTextbox(main_tab, height=140)
    log_box.pack(fill="x", padx=6, pady=(0,6))
    log_box.configure(state="disabled")

    # ---------- AT BECERİSİ ----------
    ctk.CTkLabel(skill_tab, text="At Becerisi Tuşu", font=("Segoe UI", 14, "bold")).pack(pady=(8,4))
    global horse_val
    horse_val = ctk.CTkLabel(skill_tab, text=f"Mevcut: {settings['horse_key']}")
    horse_val.pack(pady=(0,6))
    ctk.CTkButton(skill_tab, text="Tuş Ata", command=open_key_capture, width=120).pack()
    ctk.CTkLabel(skill_tab, text="İpucu: ESC → atanmış tuşu temizler.", text_color="#8ee").pack(pady=8)

    # ---------- AYARLAR ----------
    def upd_bool(var, key): settings[key] = var.get(); save_settings()
    ctk.CTkLabel(settings_tab, text="Metin bulunmazsa…", font=("Segoe UI", 14, "bold")).pack(pady=6)

    e_var = ctk.BooleanVar(value=settings["press_E"])
    ctk.CTkCheckBox(settings_tab, text="'E' basılsın", variable=e_var,
                    command=lambda: upd_bool(e_var, "press_E")).pack(pady=(0,4))
    e_row = ctk.CTkFrame(settings_tab); e_row.pack(pady=2)
    ctk.CTkLabel(e_row, text="E basma süresi (sn):").pack(side="left", padx=(0,6))
    e_sl = ctk.CTkSlider(e_row, from_=1, to=5, number_of_steps=4, width=220)
    e_sl.set(settings["press_E_time"]); e_val=ctk.CTkLabel(e_row, text=f"{settings['press_E_time']}")
    e_val.pack(side="right", padx=6)
    def e_up(v): settings["press_E_time"]=int(float(v)); e_val.configure(text=str(settings["press_E_time"])); save_settings()
    e_sl.configure(command=e_up); e_sl.pack(side="left")

    w_var = ctk.BooleanVar(value=settings["press_W"])
    ctk.CTkCheckBox(settings_tab, text="'W' basılsın", variable=w_var,
                    command=lambda: upd_bool(w_var, "press_W")).pack(pady=(8,4))
    w_row = ctk.CTkFrame(settings_tab); w_row.pack(pady=2)
    ctk.CTkLabel(w_row, text="W basma süresi (sn):").pack(side="left", padx=(0,6))
    w_sl = ctk.CTkSlider(w_row, from_=1, to=5, number_of_steps=4, width=220)
    w_sl.set(settings["press_W_time"]); w_val=ctk.CTkLabel(w_row, text=f"{settings['press_W_time']}")
    w_val.pack(side="right", padx=6)
    def w_up(v): settings["press_W_time"]=int(float(v)); w_val.configure(text=str(settings["press_W_time"])); save_settings()
    w_sl.configure(command=w_up); w_sl.pack(side="left")

    ui_root.mainloop()

# --------------- MAIN -------------------
if __name__ == "__main__":
    build_gui()
