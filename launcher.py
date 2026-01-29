import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox
import subprocess
import threading
import json
import os
import queue
import time
import signal
import sys
import psutil
from pathlib import Path


class ProcessInfo:
    def __init__(self, name, command, cwd=None):
        self.name = name
        self.command = command
        self.cwd = cwd
        self.process = None
        self.status = "stopped"
        self.output_queue = queue.Queue()
        self.error_queue = queue.Queue()
        self.log_lines = []
        self.max_log_lines = 1000


class ProcessManager:
    def __init__(self, config_path):
        self.config = self.load_config(config_path)
        self.processes = {}
        self._init_processes()

    def load_config(self, config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _init_processes(self):
        for prog in self.config["programs"]:
            self.processes[prog["name"]] = ProcessInfo(
                prog["name"], prog["command"], prog.get("cwd")
            )

    def start_process(self, name):
        proc_info = self.processes[name]
        if proc_info.status == "running":
            return False

        try:
            cwd = proc_info.cwd if proc_info.cwd else None

            # 如果是Python程序，添加-u参数禁用输出缓冲
            cmd = proc_info.command
            if "python" in cmd.lower() and "-u" not in cmd:
                cmd = cmd.replace("python", "python -u", 1)

            proc_info.process = subprocess.Popen(
                cmd,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                cwd=cwd,
            )
            proc_info.status = "running"

            threading.Thread(
                target=self._read_output, args=(name,), daemon=True
            ).start()

            return True
        except Exception as e:
            proc_info.status = "error"
            return False

    def stop_process(self, name):
        proc_info = self.processes[name]
        if proc_info.process:
            pid = proc_info.process.pid

            try:
                subprocess.run(
                    f"taskkill /F /PID {pid} /T",
                    shell=True,
                    capture_output=True,
                    timeout=3,
                )
            except Exception:
                pass

            try:
                parent = psutil.Process(pid)
                for child in parent.children(recursive=True):
                    try:
                        child.kill()
                    except:
                        pass
                parent.kill()
            except psutil.NoSuchProcess:
                pass
            except Exception:
                pass

        proc_info.status = "stopped"
        proc_info.process = None

    def _read_output(self, name):
        proc_info = self.processes[name]
        process = proc_info.process

        def reader(stream, queue_obj):
            try:
                for line in iter(stream.readline, ""):
                    if line:
                        timestamp = time.strftime("%H:%M:%S")
                        queue_obj.put(f"[{timestamp}] {line}")
                        proc_info.log_lines.append(f"[{timestamp}] {line}")
                        if len(proc_info.log_lines) > proc_info.max_log_lines:
                            proc_info.log_lines.pop(0)
            except:
                pass

        t1 = threading.Thread(
            target=reader, args=(process.stdout, proc_info.output_queue)
        )
        t2 = threading.Thread(
            target=reader, args=(process.stderr, proc_info.error_queue)
        )
        t1.daemon = True
        t2.daemon = True
        t1.start()
        t2.start()

        process.wait()
        proc_info.status = "stopped"


class LauncherGUI:
    def __init__(self, process_manager):
        self.pm = process_manager
        self.selected_process = None
        self.update_timer = None

        self.root = tk.Tk()
        self.root.title("启动器")
        self.root.geometry("900x600")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self._setup_ui()
        self._auto_start()
        self._start_update_loop()

    def _setup_ui(self):
        main_frame = ttk.Frame(self.root)
        main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        paned = ttk.PanedWindow(main_frame, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)

        # 左侧：程序列表
        left_frame = ttk.Frame(paned)
        paned.add(left_frame, weight=1)

        ttk.Label(left_frame, text="程序列表", font=("Arial", 10, "bold")).pack(pady=5)

        self.program_list = ttk.Treeview(
            left_frame, columns=("status",), show="tree headings", height=20
        )
        self.program_list.heading("#0", text="名称")
        self.program_list.heading("status", text="状态")
        self.program_list.column("#0", width=150)
        self.program_list.column("status", width=60)
        self.program_list.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        self.program_list.bind("<<TreeviewSelect>>", self._on_program_select)

        # 右侧：日志区域
        right_frame = ttk.Frame(paned)
        paned.add(right_frame, weight=3)

        top_frame = ttk.Frame(right_frame)
        top_frame.pack(fill=tk.X, pady=5)

        ttk.Label(top_frame, text="日志输出", font=("Arial", 10, "bold")).pack(
            side=tk.LEFT
        )

        self.auto_scroll_var = tk.BooleanVar(value=self.pm.config["ui"]["auto_scroll"])
        ttk.Checkbutton(top_frame, text="自动滚动", variable=self.auto_scroll_var).pack(
            side=tk.RIGHT, padx=5
        )

        button_frame = ttk.Frame(right_frame)
        button_frame.pack(fill=tk.X, pady=5)

        ttk.Button(button_frame, text="启动", command=self._start_selected).pack(
            side=tk.LEFT, padx=5
        )
        ttk.Button(button_frame, text="停止", command=self._stop_selected).pack(
            side=tk.LEFT, padx=5
        )
        ttk.Button(button_frame, text="清空日志", command=self._clear_log).pack(
            side=tk.LEFT, padx=5
        )

        ttk.Separator(button_frame, orient=tk.VERTICAL).pack(
            side=tk.LEFT, padx=10, fill=tk.Y
        )

        ttk.Button(button_frame, text="全部启动", command=self._start_all).pack(
            side=tk.LEFT, padx=5
        )
        ttk.Button(button_frame, text="全部停止", command=self._stop_all).pack(
            side=tk.LEFT, padx=5
        )

        self.log_text = scrolledtext.ScrolledText(
            right_frame, wrap=tk.WORD, font=("Consolas", 9)
        )
        self.log_text.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # 填充程序列表
        for name, proc_info in self.pm.processes.items():
            self.program_list.insert(
                "", "end", name, text=name, values=(proc_info.status,)
            )

    def _auto_start(self):
        for prog in self.pm.config["programs"]:
            if prog.get("auto_start", False):
                self.pm.start_process(prog["name"])

    def _on_program_select(self, event):
        selection = self.program_list.selection()
        if selection:
            self.selected_process = selection[0]
            self._load_log()

    def _start_selected(self):
        if self.selected_process:
            self.pm.start_process(self.selected_process)

    def _stop_selected(self):
        if self.selected_process:
            self.pm.stop_process(self.selected_process)

    def _start_all(self):
        for name in self.pm.processes.keys():
            self.pm.start_process(name)

    def _stop_all(self):
        for name in self.pm.processes.keys():
            self.pm.stop_process(name)

    def _clear_log(self):
        if self.selected_process:
            self.pm.processes[self.selected_process].log_lines = []
            self._load_log()

    def _load_log(self):
        if not self.selected_process:
            return

        proc_info = self.pm.processes[self.selected_process]
        self.log_text.delete(1.0, tk.END)
        for line in proc_info.log_lines:
            self.log_text.insert(tk.END, line)

        if self.auto_scroll_var.get():
            self.log_text.see(tk.END)

    def _start_update_loop(self):
        self._update_status()
        self._process_queues()
        if self.selected_process and self.auto_scroll_var.get():
            self._load_log()
        self.update_timer = self.root.after(100, self._start_update_loop)

    def _update_status(self):
        for name, proc_info in self.pm.processes.items():
            if self.program_list.exists(name):
                self.program_list.set(name, "status", proc_info.status)

    def _process_queues(self):
        for name, proc_info in self.pm.processes.items():
            while not proc_info.output_queue.empty():
                try:
                    line = proc_info.output_queue.get_nowait()
                    proc_info.log_lines.append(line)
                    if len(proc_info.log_lines) > proc_info.max_log_lines:
                        proc_info.log_lines.pop(0)
                except:
                    pass
            while not proc_info.error_queue.empty():
                try:
                    line = proc_info.error_queue.get_nowait()
                    proc_info.log_lines.append(line)
                    if len(proc_info.log_lines) > proc_info.max_log_lines:
                        proc_info.log_lines.pop(0)
                except:
                    pass

    def on_close(self):
        self.root.withdraw()
        threading.Thread(target=self._cleanup, daemon=True).start()

        if self.update_timer:
            self.root.after_cancel(self.update_timer)

        self.root.quit()
        self.root.destroy()

    def _cleanup(self):
        for name in list(self.pm.processes.keys()):
            self.pm.stop_process(name)

    def run(self):
        self.root.mainloop()


def main():
    config_path = Path(__file__).parent / "launcher_config.json"

    if not config_path.exists():
        print(f"配置文件不存在: {config_path}")
        return

    try:
        pm = ProcessManager(config_path)
        gui = LauncherGUI(pm)
        gui.run()
    except Exception as e:
        print(f"启动失败: {e}")


if __name__ == "__main__":
    main()
