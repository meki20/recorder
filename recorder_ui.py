import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import os
import time
import threading
import struct
import numpy as np
from datetime import datetime

from serial_reader import SerialReader
from paketi import preberi_pakete, unstuff_bytes, crc16

BYTES_PER_SAMPLE = {1: 2, 2: 2, 3: 2}
RESOLUTION = {1: 0.00875, 2: 0.000061, 3: 0.0015}
UNITS = {1: "°/s", 2: "g", 3: "mGauss"}
NAMES = {1: "Gyroscope", 2: "Accelerometer", 3: "Magnetometer"}

MOVES = ["Hook", "Jab", "Cross", "Uppercut"]
TYPES = ["correct", "incorrect"]
PORT = "/dev/ttyACM0"


class MatplotGraph(ttk.Frame):
    def __init__(self, parent, title: str, y_label: str):
        super().__init__(parent)
        self.title_text = title
        self.y_label = y_label
        
        try:
            import matplotlib
            matplotlib.use('TkAgg')
            from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
            from matplotlib.figure import Figure
            
            self.fig = Figure(figsize=(10, 3.5), dpi=100)
            self.ax = self.fig.add_subplot(111)
            self.ax.set_xlabel("Time [s]")
            self.ax.set_ylabel(y_label)
            self.ax.set_title(title)
            self.ax.grid(True, alpha=0.3)
            
            self.x_data = []
            self.y_data = [[], [], []]
            colors = ['blue', 'magenta', 'yellow']
            labels = ['x', 'y', 'z']
            self.lines = []
            for i in range(3):
                line, = self.ax.plot([], [], color=colors[i], label=labels[i])
                self.lines.append(line)
            self.ax.legend(loc='upper right', fontsize=8)
            
            self.canvas = FigureCanvasTkAgg(self.fig, master=self)
            self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
            self.has_matplotlib = True
        except ImportError:
            self.has_matplotlib = False
            ttk.Label(self, text=f"{title}\n(matplotlib not available)", 
                     background='white', padding=20).pack()
    
    def plot_data(self, data: np.ndarray, f_vz: float, start_idx: int = None, end_idx: int = None):
        if not self.has_matplotlib:
            return
        
        self.ax.clear()
        self.ax.set_xlabel("Time [s]")
        self.ax.set_ylabel(self.y_label)
        self.ax.set_title(self.title_text)
        self.ax.grid(True, alpha=0.3)
        
        if len(data) == 0:
            self.canvas.draw()
            return
        
        d = data[start_idx:end_idx] if start_idx and end_idx else data
        t = np.arange(len(d)) / f_vz
        
        colors = ['blue', 'magenta', 'yellow']
        labels = ['x', 'y', 'z']
        for i in range(3):
            self.ax.plot(t, d[:, i], color=colors[i], label=labels[i])
        
        self.ax.legend(loc='upper right', fontsize=8)
        
        f_vz_str = f"Fvz = {f_vz:.2f}Hz"
        self.ax.set_title(f"{self.title_text} ({f_vz_str}, n={len(d)})")
        self.canvas.draw()
    
    def clear(self):
        if not self.has_matplotlib:
            return
        self.ax.clear()
        self.ax.set_xlabel("Time [s]")
        self.ax.set_ylabel(self.y_label)
        self.ax.set_title(self.title_text)
        self.ax.grid(True, alpha=0.3)
        self.canvas.draw()


class RecordTab(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.serial = None
        self.recording = False
        self.thread = None
        self.file = None
        self.sample_count = 0
        
        self.move_var = tk.StringVar(value=MOVES[0])
        self.type_var = tk.StringVar(value=TYPES[0])
        
        self.sensor_data = {1: [], 2: [], 3: []}
        
        self._setup_ui()
    
    def _setup_ui(self):
        ctrl = ttk.LabelFrame(self, text="Recording Controls", padding=10)
        ctrl.pack(fill=tk.X, pady=(0, 10), padx=10)
        
        ttk.Label(ctrl, text="Move:").pack(side=tk.LEFT)
        for m in MOVES:
            ttk.Radiobutton(ctrl, text=m, value=m, variable=self.move_var).pack(side=tk.LEFT, padx=3)
        
        ttk.Label(ctrl, text="  Type:").pack(side=tk.LEFT)
        for t in TYPES:
            ttk.Radiobutton(ctrl, text=t.capitalize(), value=t, variable=self.type_var).pack(side=tk.LEFT, padx=3)
        
        self.start_btn = ttk.Button(ctrl, text="START RECORDING", command=self.start)
        self.start_btn.pack(side=tk.RIGHT, padx=5)
        
        self.stop_btn = ttk.Button(ctrl, text="STOP RECORDING", command=self.stop, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.RIGHT)
        
        self.gyro_canvas = tk.Canvas(self, bg="white", height=200)
        self.gyro_canvas.pack(fill=tk.BOTH, expand=True, pady=(0, 5), padx=10)
        
        self.accel_canvas = tk.Canvas(self, bg="white", height=200)
        self.accel_canvas.pack(fill=tk.BOTH, expand=True, padx=10)
        
        status = ttk.Frame(self)
        status.pack(fill=tk.X, pady=(10, 0), padx=10)
        
        self.status = ttk.Label(status, text="Ready - Select move and click START", 
                                 relief=tk.SUNKEN, anchor=tk.W)
        self.status.pack(side=tk.LEFT, fill=tk.X, expand=True)
        
        self.info_lbl = ttk.Label(status, text="", relief=tk.SUNKEN, width=25)
        self.info_lbl.pack(side=tk.RIGHT)
    
    def get_path(self):
        base = os.path.join(os.path.dirname(__file__), "captured_data")
        move = self.move_var.get()
        typ = self.type_var.get()
        path = os.path.join(base, move, typ)
        os.makedirs(path, exist_ok=True)
        
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        short = "c" if typ == "correct" else "i"
        name = f"output_{ts}_{move[:2]}{short}.bin"
        return os.path.join(path, name)
    
    def parse_packet(self, data: bytes):
        if len(data) < 10:
            return
        try:
            unstuffed = unstuff_bytes(data[1:])
            if len(unstuffed) < 8:
                return
            rcrc = struct.unpack('<H', unstuffed[-2:])[0]
            ccrc = crc16(unstuffed[:-2])
            if rcrc != ccrc:
                return
            ts = struct.unpack('<I', unstuffed[0:4])[0] / 1000.0
            chunks = unstuffed[6:-2]
            pos = 0
            while pos + 4 <= len(chunks):
                cid = chunks[pos]
                csize = struct.unpack('<H', chunks[pos+1:pos+3])[0] + 1
                cdata = chunks[pos+4:pos+4+csize]
                if cid in [1, 2, 3]:
                    bps = BYTES_PER_SAMPLE[cid]
                    dtype = f"<i{bps}"
                    vals = np.frombuffer(cdata, dtype=dtype)
                    scale = RESOLUTION[cid]
                    samples = vals.reshape(-1, 3) * scale
                    self.sensor_data[cid].append((ts, samples))
                pos += 4 + csize
        except Exception:
            pass
    
    def record_loop(self):
        while self.recording:
            packets = self.serial.get_all()
            for p in packets:
                self.parse_packet(p)
                if self.file:
                    self.file.write(b'\xff\xff' + p)
                self.sample_count += 1
            if packets:
                self.after(0, self.update_ui)
            time.sleep(0.05)
    
    def start(self):
        try:
            self.serial = SerialReader(PORT, 115200)
            self.serial.start()
        except Exception as e:
            messagebox.showerror("Error", f"Cannot open {PORT}: {e}")
            return
        
        self.file = open(self.get_path(), 'wb')
        self.recording = True
        self.sample_count = 0
        self.sensor_data = {1: [], 2: [], 3: []}
        
        self.thread = threading.Thread(target=self.record_loop, daemon=True)
        self.thread.start()
        
        self.start_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)
        self.status.config(text="Recording...")
    
    def stop(self):
        self.recording = False
        if self.serial:
            self.serial.stop()
            self.serial = None
        if self.file:
            self.file.close()
            self.file = None
        self.start_btn.config(state=tk.NORMAL)
        self.stop_btn.config(state=tk.DISABLED)
        self.status.config(text="Stopped")
        self.info_lbl.config(text="")
    
    def update_ui(self):
        gyro = len(self.sensor_data[1])
        accel = len(self.sensor_data[2])
        self.info_lbl.config(text=f"G:{gyro} A:{accel}")
        self.status.config(text=f"Recording... Samples: {self.sample_count}")
        self.draw_signal(self.gyro_canvas, self.sensor_data[1], 500)
        self.draw_signal(self.accel_canvas, self.sensor_data[2], 500)
    
    def draw_signal(self, canvas, data, max_pts):
        canvas.delete("all")
        w = canvas.winfo_width() or 800
        h = canvas.winfo_height() or 200
        canvas.create_text(10, 10, text="Live", anchor=tk.NW, font=("Arial", 10, "bold"))
        if not data:
            return
        all_samples = []
        for ts, samples in data:
            for row in samples:
                all_samples.append(row)
        all_samples = np.array(all_samples)
        if len(all_samples) == 0:
            return
        if len(all_samples) > max_pts:
            all_samples = all_samples[-max_pts:]
        ymin, ymax = float(all_samples.min()), float(all_samples.max())
        if abs(ymax - ymin) < 0.001:
            ymin, ymax = ymin - 1, ymax + 1
        n = len(all_samples)
        colors = ["blue", "magenta", "yellow"]
        for ch in range(3):
            coords = []
            for i in range(n):
                x = 50 + (i / max(n - 1, 1)) * (w - 60)
                y = h - 30 - ((float(all_samples[i, ch]) - ymin) / (ymax - ymin)) * (h - 60)
                coords.extend([x, y])
            if coords:
                canvas.create_line(coords, fill=colors[ch], width=1)


class ViewTab(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.current_file = None
        self.gyro_graph = None
        self.accel_graph = None
        self._setup_ui()
    
    def _setup_ui(self):
        top = ttk.Frame(self)
        top.pack(fill=tk.X, padx=10, pady=10)
        
        ttk.Label(top, text="Data Directory:").pack(side=tk.LEFT)
        
        self.dir_path = os.path.join(os.path.dirname(__file__), "captured_data")
        self.dir_label = ttk.Label(top, text=self.dir_path, relief=tk.SUNKEN, 
                                   width=40, anchor=tk.W)
        self.dir_label.pack(side=tk.LEFT, padx=5)
        
        ttk.Button(top, text="Browse...", command=self.browse_dir).pack(side=tk.LEFT, padx=5)
        ttk.Button(top, text="Refresh", command=self.refresh_files).pack(side=tk.LEFT, padx=5)
        
        file_frame = ttk.Frame(self)
        file_frame.pack(fill=tk.X, padx=10)
        
        ttk.Label(file_frame, text="File:").pack(side=tk.LEFT)
        
        self.file_var = tk.StringVar()
        self.file_combo = ttk.Combobox(file_frame, textvariable=self.file_var, 
                                        state='readonly', width=50)
        self.file_combo.pack(side=tk.LEFT, padx=5)
        self.file_combo.bind('<<ComboboxSelected>>', self.on_file_selected)
        
        ttk.Button(file_frame, text="Load", command=self.load_file).pack(side=tk.LEFT, padx=5)
        
        self.graphs_frame = ttk.Frame(self)
        self.graphs_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        self.status = ttk.Label(self, text="Select a file to view", 
                                relief=tk.SUNKEN, anchor=tk.W)
        self.status.pack(fill=tk.X, padx=10, pady=(0, 10))
    
    def browse_dir(self):
        d = filedialog.askdirectory(initialdir=self.dir_path)
        if d:
            self.dir_path = d
            self.dir_label.config(text=d)
            self.refresh_files()
    
    def refresh_files(self):
        files = []
        for root, dirs, filenames in os.walk(self.dir_path):
            for f in filenames:
                if f.endswith('.bin'):
                    files.append(os.path.relpath(os.path.join(root, f), self.dir_path))
        files.sort()
        self.file_combo['values'] = files
        if files:
            self.file_var.set(files[0])
    
    def on_file_selected(self, event=None):
        pass
    
    def load_file(self):
        if not self.file_var.get():
            return
        
        filepath = os.path.join(self.dir_path, self.file_var.get())
        if not os.path.exists(filepath):
            messagebox.showerror("Error", f"File not found: {filepath}")
            return
        
        try:
            paketi = preberi_pakete(filepath)
            self.status.config(text=f"Loaded: {len(paketi)} packets")
            
            gyro_data, gyro_fvz = self.get_sensor_data(paketi, 1)
            accel_data, accel_fvz = self.get_sensor_data(paketi, 2)
            
            for widget in self.graphs_frame.winfo_children():
                widget.destroy()
            
            self.gyro_graph = MatplotGraph(self.graphs_frame, "Gyroscope", "°/s")
            self.gyro_graph.pack(fill=tk.BOTH, expand=True, pady=(0, 5))
            
            self.accel_graph = MatplotGraph(self.graphs_frame, "Accelerometer", "g")
            self.accel_graph.pack(fill=tk.BOTH, expand=True)
            
            if len(gyro_data) > 0:
                self.gyro_graph.plot_data(gyro_data, gyro_fvz)
            if len(accel_data) > 0:
                self.accel_graph.plot_data(accel_data, accel_fvz)
                
        except Exception as e:
            messagebox.showerror("Error", f"Failed to load: {e}")
    
    def get_sensor_data(self, paketi, sens_id):
        timestamps = []
        for p in paketi:
            if p.id == sens_id:
                timestamps.append(p.ts)
        
        if len(timestamps) < 2:
            return np.array([]), 100.0
        
        t_diffs = [timestamps[i+1] - timestamps[i] for i in range(len(timestamps) - 1)]
        T_paket = np.mean(t_diffs)
        
        nvz = []
        for p in paketi:
            if p.id == sens_id:
                bps = BYTES_PER_SAMPLE.get(p.id)
                n_samples = len(p.data) // (3 * bps)
                nvz.append(n_samples)
        N_vz = np.mean(nvz) if nvz else 1
        F_vz = float(N_vz / T_paket) if T_paket > 0 else 100.0
        
        rows = []
        for p in paketi:
            if p.id == sens_id:
                bps = BYTES_PER_SAMPLE.get(p.id)
                dtype = f"<i{bps}"
                values = np.frombuffer(p.data.tobytes(), dtype=dtype)
                scale = RESOLUTION.get(p.id)
                samples = values.reshape(-1, 3) * scale
                rows.append(samples)
        
        if rows:
            return np.vstack(rows), F_vz
        return np.array([]), F_vz


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Data Recorder - Martial Arts Training")
        self.root.geometry("1000x750")
        self.root.minsize(800, 600)
        
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=True)
        
        self.record_tab = RecordTab(self.notebook)
        self.notebook.add(self.record_tab, text="  Record  ")
        
        self.view_tab = ViewTab(self.notebook)
        self.notebook.add(self.view_tab, text="  View Data  ")
        
        self.view_tab.refresh_files()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()