"""端口识别的后台执行器。

一键识别会去打开本机每一个串口，蓝牙串口和半掉线的 USB 转串口都可能
让 open() 阻塞几秒到十几秒。因此识别必须离开 UI 线程，并且可取消。

用法::

    worker = ScanWorker(quick=True, skip_busy=["COM17"])
    worker.progress.connect(...)     # (port, baud) 每试一个组合
    worker.found.connect(...)        # ScanResult 每完成一个端口
    worker.finished_.connect(...)    # 全部结束（list[ScanResult]）
    worker.start()
    ...
    worker.cancel()                  # 立即让工作线程收工
"""
from __future__ import annotations

import threading
from typing import Iterable, List, Optional

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QWidget

from ..serialscan import ScanResult, scan_all


class AsyncTask(QObject):
    """把一个会阻塞的调用（打开/关闭串口等）挪到后台线程执行。

    打开串口在某些驱动下会阻塞数秒；直接在槽函数里调用会让整个界面假死，
    因此统一走这里：done(result) 回到主线程再更新 UI。
    """

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._fn = fn
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="async-task")
        self._thread.start()

    def _run(self) -> None:
        try:
            self.done.emit(self._fn())
        except Exception as exc:  # noqa: BLE001
            self.failed.emit("%s: %s" % (type(exc).__name__, exc))


class ScanWorker(QObject):
    """在独立线程里跑 scan_all，结果用信号回主线程。"""

    progress = Signal(str, int)        # 端口, 波特率
    port_started = Signal(str, int, int)   # 端口, 第几个, 共几个
    found = Signal(object)             # ScanResult
    finished_ = Signal(list)           # list[ScanResult]
    failed = Signal(str)

    def __init__(self, quick: bool = True, skip_busy: Iterable[str] = (),
                 ports: Optional[List[object]] = None,
                 parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.quick = quick
        self.skip_busy = list(skip_busy)
        self.ports = list(ports) if ports else None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._done = False

    # ---- 控制 ----
    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="port-scan", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return self._thread is not None and not self._done

    # ---- 线程体 ----
    def _run(self) -> None:
        try:
            results = scan_all(
                quick=self.quick,
                ports=self.ports,
                stop_event=self._stop,
                on_try=lambda port, baud: self.progress.emit(port, baud),
                on_port=lambda port, idx, total: self.port_started.emit(port, idx, total),
                on_result=lambda row: self.found.emit(row),
                skip_busy=self.skip_busy,
            )
            self.finished_.emit(results)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit("%s: %s" % (type(exc).__name__, exc))
            self.finished_.emit([])
        finally:
            self._done = True
