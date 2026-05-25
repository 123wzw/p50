import os
import json
import time
import uuid
import threading
import queue
from typing import Optional, Dict, Set, Callable
from enum import Enum

from config import TASK_DIR


class TaskStatus(str, Enum):
    PENDING = "pending"
    UPLOADING = "uploading"
    UPLOADED = "uploaded"
    TRANSCODING = "transcoding"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskManager:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._tasks: Dict[str, dict] = {}
                    cls._instance._data_lock = threading.Lock()
                    cls._instance._subscribers: Dict[str, Set[queue.Queue]] = {}
                    cls._instance._subscribers_lock = threading.Lock()
        return cls._instance

    def create_task(
        self,
        filename: str,
        file_size: int = 0,
        output_name: Optional[str] = None,
        segment_duration: int = 10,
        delete_source: bool = True
    ) -> str:
        task_id = str(uuid.uuid4())
        task_data = {
            "task_id": task_id,
            "filename": filename,
            "file_size": file_size,
            "output_name": output_name or task_id,
            "segment_duration": segment_duration,
            "delete_source": delete_source,
            "status": TaskStatus.PENDING,
            "progress": 0,
            "message": "任务已创建，等待上传",
            "created_at": time.time(),
            "updated_at": time.time(),
            "result": None,
            "error": None
        }
        with self._data_lock:
            self._tasks[task_id] = task_data
            with self._subscribers_lock:
                self._subscribers[task_id] = set()
        self._save_task(task_id, task_data)
        return task_id

    def update_task(self, task_id: str, **kwargs):
        with self._data_lock:
            if task_id in self._tasks:
                self._tasks[task_id].update(kwargs)
                self._tasks[task_id]["updated_at"] = time.time()
                task_data = self._tasks[task_id].copy()
                self._save_task(task_id, self._tasks[task_id])
                self._notify_subscribers(task_id, task_data)

    def subscribe(self, task_id: str) -> queue.Queue:
        q = queue.Queue(maxsize=100)
        with self._subscribers_lock:
            if task_id not in self._subscribers:
                self._subscribers[task_id] = set()
            self._subscribers[task_id].add(q)
        with self._data_lock:
            if task_id in self._tasks:
                try:
                    q.put_nowait(self._tasks[task_id].copy())
                except queue.Full:
                    pass
        return q

    def unsubscribe(self, task_id: str, q: queue.Queue):
        with self._subscribers_lock:
            if task_id in self._subscribers:
                self._subscribers[task_id].discard(q)

    def _notify_subscribers(self, task_id: str, task_data: dict):
        with self._subscribers_lock:
            subscribers = self._subscribers.get(task_id, set()).copy()
        for q in subscribers:
            try:
                q.put_nowait(task_data)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(task_data)
                except queue.Empty:
                    pass

    def get_task(self, task_id: str) -> Optional[dict]:
        with self._data_lock:
            task = self._tasks.get(task_id)
            if task:
                return task.copy()
        return self._load_task(task_id)

    def get_all_tasks(self) -> list:
        with self._data_lock:
            return [task.copy() for task in self._tasks.values()]

    def cancel_task(self, task_id: str) -> bool:
        with self._data_lock:
            if task_id in self._tasks:
                self._tasks[task_id]["status"] = TaskStatus.CANCELLED
                self._tasks[task_id]["message"] = "任务已取消"
                task_data = self._tasks[task_id].copy()
                self._save_task(task_id, self._tasks[task_id])
                self._notify_subscribers(task_id, task_data)
                return True
        return False

    def _save_task(self, task_id: str, task_data: dict):
        try:
            task_file = os.path.join(TASK_DIR, f"{task_id}.json")
            with open(task_file, "w", encoding="utf-8") as f:
                json.dump(task_data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"保存任务状态失败: {e}")

    def _load_task(self, task_id: str) -> Optional[dict]:
        try:
            task_file = os.path.join(TASK_DIR, f"{task_id}.json")
            if os.path.exists(task_file):
                with open(task_file, "r", encoding="utf-8") as f:
                    task = json.load(f)
                    with self._data_lock:
                        self._tasks[task_id] = task
                    with self._subscribers_lock:
                        if task_id not in self._subscribers:
                            self._subscribers[task_id] = set()
                    return task.copy()
        except Exception:
            pass
        return None


task_manager = TaskManager()
