"""
长任务进程管理基建 —— 性能测试 / 安全扫描 / MQTT 三模块共用。

职责边界（重要）
---------------
本模块**只管三件事**：拉起进程、读回数据、杀干净进程。

它不知道任何业务概念（压测 / 漏洞 / MQTT 消息），
也**不依赖 Celery / Channels / Redis** —— 因此单测只需一个临时目录 + 一个假脚本，
不联网、不起服务（方案 §4.4 的可测性要求）。

通信机制
--------
子进程写 JSONL 到 ``<run_dir>/output.jsonl``，本模块 tail 该文件。

选型理由见方案 §3.3：
    - 子进程不回推 HTTP（免鉴权、免端口）、不直连 Redis（免 import channels）；
    - 子进程崩溃后文件仍在，可事后排查；
    - 纯文件 → 易单测。

子进程 stdout/stderr 仍会被捕获，但只作**兜底**（如未捕获异常的 traceback），
结构化数据一律走 JSONL。

红线
----
**不改动** ``apps/app_automation/executors/app_executor.py``（已在稳定跑）。
新模块基于本类构建，旧模块自愿迁移。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional, Sequence, Union

from django.conf import settings

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

OUTPUT_FILENAME = 'output.jsonl'
CANCEL_FILENAME = 'CANCEL'
ARTIFACTS_DIRNAME = 'artifacts'

#: 解码回退链。中文 Windows 上子进程可能是 GBK 输出，
#: 直接 utf-8 + errors='ignore' 会静默丢字（现有 app_executor.py 就有这个问题）。
DECODE_CHAIN = ('utf-8-sig', 'utf-8', 'gb18030', 'gbk', 'cp936', 'latin1')

STATUS_SUCCESS = 'success'
STATUS_FAILED = 'failed'
STATUS_CANCELLED = 'cancelled'

#: 事件类型（方案 §4.2 统一 WS 协议）
EVENT_LOG = 'log'
EVENT_PROGRESS = 'progress'
EVENT_STATUS = 'status'
EVENT_SAMPLE = 'sample'
EVENT_DONE = 'done'

# Windows 隐藏控制台窗口，避免长任务弹出黑框
_CREATE_NO_WINDOW = 0x08000000


# --------------------------------------------------------------------------- #
# 编码
# --------------------------------------------------------------------------- #

def decode_bytes(data: Union[bytes, str]) -> str:
    """把子进程输出字节解码为字符串，按回退链逐级尝试，绝不静默丢字。"""
    if data is None:
        return ''
    if isinstance(data, str):
        return data
    for enc in DECODE_CHAIN:
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode('utf-8', errors='replace')


# --------------------------------------------------------------------------- #
# 运行目录
# --------------------------------------------------------------------------- #

def task_runs_root() -> Path:
    """长任务产物根目录。

    独立于 ``MEDIA_ROOT`` —— ``MEDIA_URL='/media/'`` 意味着 MEDIA_ROOT 下文件
    无需认证即可公开访问，而这里会存放压测报告、扫描 raw JSON（含源码路径与片段）、
    MQTT 消息 payload。见方案 R13。
    """
    root = getattr(settings, 'TASK_RUNS_ROOT', None)
    if not root:
        root = os.path.join(settings.BASE_DIR, 'private_task_runs')
    return Path(root)


def get_run_dir(module: str, run_id: Union[int, str]) -> Path:
    """``<TASK_RUNS_ROOT>/<module>/<run_id>/``"""
    return task_runs_root() / str(module) / str(run_id)


def ensure_run_dir(module: str, run_id: Union[int, str]) -> Path:
    """确保运行目录存在（含 artifacts 子目录）。"""
    d = get_run_dir(module, run_id)
    (d / ARTIFACTS_DIRNAME).mkdir(parents=True, exist_ok=True)
    return d


def jsonl_path(module: str, run_id: Union[int, str]) -> Path:
    return get_run_dir(module, run_id) / OUTPUT_FILENAME


def artifacts_dir(module: str, run_id: Union[int, str]) -> Path:
    return get_run_dir(module, run_id) / ARTIFACTS_DIRNAME


def request_cancel(module: str, run_id: Union[int, str]) -> bool:
    """Django 侧请求取消：创建 CANCEL 哨兵文件。返回是否成功。"""
    try:
        d = get_run_dir(module, run_id)
        d.mkdir(parents=True, exist_ok=True)
        (d / CANCEL_FILENAME).write_text(str(time.time()), encoding='utf-8')
        return True
    except OSError as exc:
        logger.warning('写入 CANCEL 哨兵失败 module=%s run=%s: %s', module, run_id, exc)
        return False


def cancel_requested(run_dir: Union[str, Path]) -> bool:
    """子进程侧调用：Django 是否已请求取消。"""
    return (Path(run_dir) / CANCEL_FILENAME).exists()


def clear_cancel_flag(run_dir: Union[str, Path]) -> None:
    """重跑前清掉上一轮的 CANCEL 哨兵，否则子进程一启动就退出。"""
    p = Path(run_dir) / CANCEL_FILENAME
    try:
        if p.exists():
            p.unlink()
    except OSError:
        pass


def cleanup_run_dir(module: str, run_id: Union[int, str]) -> bool:
    """删除整个运行目录（产物清理用）。"""
    d = get_run_dir(module, run_id)
    if not d.exists():
        return False
    shutil.rmtree(d, ignore_errors=True)
    return not d.exists()


# --------------------------------------------------------------------------- #
# JSONL 读写
# --------------------------------------------------------------------------- #

def append_event(path: Union[str, Path], event: Dict[str, Any]) -> None:
    """子进程侧：追加一条事件（单行 JSON）。

    单行写入 + flush，保证 tail 侧能及时读到；不加锁，因为约定**只有一个写者**。
    """
    line = json.dumps(event, ensure_ascii=False, default=str)
    with open(path, 'a', encoding='utf-8') as fp:
        fp.write(line + '\n')
        fp.flush()


def iter_events(text: str) -> Iterable[Dict[str, Any]]:
    """解析一段文本里的 JSONL 事件；坏行跳过（不因一行脏数据中断整个 tail）。"""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            logger.debug('跳过无法解析的 JSONL 行: %.120s', line)
            continue
        if isinstance(obj, dict):
            yield obj


def read_events(path: Union[str, Path]) -> list:
    """一次性读取整个 JSONL 文件（事后分析 / 单测用）。"""
    p = Path(path)
    if not p.exists():
        return []
    return list(iter_events(p.read_text(encoding='utf-8', errors='replace')))


class JsonlWriter:
    """子进程侧便捷写入器。

    用法::

        w = JsonlWriter(run_dir / 'output.jsonl')
        w.log('开始压测', level='info')
        w.progress(30, stage='ramping')
        w.sample({'rps': 120.5})
        w.done({'total': 1000})
    """

    def __init__(self, path: Union[str, Path]):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def write(self, event: Dict[str, Any]) -> None:
        event.setdefault('ts', time.time())
        with self._lock:
            append_event(self.path, event)

    def log(self, message: str, level: str = 'info') -> None:
        self.write({'type': EVENT_LOG, 'level': level, 'message': message})

    def progress(self, percent: float, stage: str = '', detail: str = '') -> None:
        evt = {'type': EVENT_PROGRESS, 'percent': percent}
        if stage:
            evt['stage'] = stage
        if detail:
            evt['detail'] = detail
        self.write(evt)

    def status(self, status: str) -> None:
        self.write({'type': EVENT_STATUS, 'status': status})

    def sample(self, data: Dict[str, Any]) -> None:
        self.write({'type': EVENT_SAMPLE, 'data': data})

    def done(self, summary: Optional[Dict[str, Any]] = None) -> None:
        self.write({'type': EVENT_DONE, 'summary': summary or {}})


# --------------------------------------------------------------------------- #
# 进程树清理
# --------------------------------------------------------------------------- #

def process_alive(pid: Optional[int]) -> bool:
    """判断进程是否**仍在运行**（已退出但句柄未释放的进程算「已死」）。

    Windows 上用 ``GetExitCodeProcess`` 判 ``STILL_ACTIVE``(259)，
    比单纯 ``OpenProcess`` 成功与否准确 —— 后者对已退出的进程也可能拿到句柄。
    """
    if not pid or pid <= 0:
        return False
    try:
        if os.name == 'nt':
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            handle = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        os.kill(pid, 0)
        return True
    except Exception:  # noqa: BLE001
        return False


class _WinJobObject:
    """Windows Job Object —— 可靠管控「进程树」的唯一方式。

    为什么需要它
    ------------
    ``taskkill /F /T /PID <pid>`` 要求**目标进程仍然存在**才能遍历其子树。
    但 cancen 的典型时序是：

        写 CANCEL → 子进程优雅退出（很快，比如 0.4s）→ 我们再去 taskkill
        → "错误: 没有找到进程" → 它派生的孙进程（locust worker / paho 派生的子进程）变成孤儿

    Job Object 在**子进程启动时**就把整棵树绑进去，之后无论父进程是否已退出，
    ``TerminateJobObject`` 都能杀掉 Job 内所有成员。零新增依赖（ctypes 调 kernel32）。

    失败时不影响主流程 —— 调用方仍有 taskkill 作为兜底。
    """

    PROCESS_TERMINATE = 0x0001
    PROCESS_SET_QUOTA = 0x0100

    def __init__(self):
        self.handle = None
        self._ker = None
        #: 是否已成功把进程纳入 Job。``available`` 只表示「Job 句柄创建成功」，
        #: 不代表 ``assign()`` 成功过 —— 二者必须区分（B2 教训：assign 失败时
        #: terminate 空 Job 会返回 True 但什么都不杀，导致 cancel 静默失效）。
        self.assigned = False
        if os.name != 'nt':
            return
        try:
            import ctypes
            from ctypes import wintypes
            ker = ctypes.WinDLL('kernel32', use_last_error=True)
            ker.CreateJobObjectW.restype = wintypes.HANDLE
            ker.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            ker.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            ker.AssignProcessToJobObject.restype = wintypes.BOOL
            ker.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            ker.TerminateJobObject.restype = wintypes.BOOL
            ker.OpenProcess.restype = wintypes.HANDLE
            ker.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            ker.CloseHandle.argtypes = [wintypes.HANDLE]
            ker.CloseHandle.restype = wintypes.BOOL
            self._ker = ker
            self.handle = ker.CreateJobObjectW(None, None)
            if not self.handle:
                logger.warning('CreateJobObject 失败，进程树清理将回退到 taskkill')
                self._ker = None
        except Exception as exc:  # noqa: BLE001
            logger.warning('Job Object 不可用（%s），回退到 taskkill', exc)
            self._ker = None

    @property
    def available(self) -> bool:
        return bool(self.handle) and self._ker is not None

    def assign(self, pid: int) -> bool:
        """把进程（及其未来的所有后代）纳入 Job。必须在子进程启动后立刻调用。"""
        if not self.available or not pid:
            return False
        import ctypes
        from ctypes import wintypes
        h = self._ker.OpenProcess(self.PROCESS_SET_QUOTA | self.PROCESS_TERMINATE,
                                  False, wintypes.DWORD(int(pid)))
        if not h:
            logger.warning('OpenProcess 失败 pid=%s，进程树清理回退到 taskkill', pid)
            return False
        try:
            ok = self._ker.AssignProcessToJobObject(wintypes.HANDLE(self.handle), h)
            if ok:
                self.assigned = True
            else:
                logger.warning('AssignProcessToJobObject 失败 pid=%s（errno=%s），回退到 taskkill',
                               pid, ctypes.get_last_error())
            return bool(ok)
        finally:
            self._ker.CloseHandle(h)

    def terminate(self, exit_code: int = 1) -> bool:
        """杀掉 Job 内**所有**进程（含父进程已退出后留下的孤儿孙进程）。"""
        if not self.available:
            return False
        import ctypes
        from ctypes import wintypes
        try:
            return bool(self._ker.TerminateJobObject(wintypes.HANDLE(self.handle),
                                                     wintypes.UINT(exit_code)))
        except Exception as exc:  # noqa: BLE001
            logger.warning('TerminateJobObject 失败: %s', exc)
            return False

    def close(self) -> None:
        if self.available:
            try:
                self._ker.CloseHandle(self.handle)
            except Exception:  # noqa: BLE001
                pass
            self.handle = None
            self._ker = None
        self.assigned = False


def kill_process_tree(pid: int, timeout: float = 10.0) -> bool:
    """杀掉进程及其**整棵子树**。

    Windows 上 ``terminate()`` 只杀单个 pid，locust 的 worker 进程、
    由子进程再派生的进程都会漏（方案 §4.1 血泪项），故用 ``taskkill /F /T``。

    返回是否成功（失败不抛异常，由调用方决定后续）。
    """
    if pid is None or pid <= 0:
        return False
    try:
        if os.name == 'nt':
            res = subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(pid)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=timeout,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0:
                return True
            logger.warning('taskkill 返回 %s: %s', res.returncode,
                           decode_bytes(res.stderr).strip()[:200])
        else:
            import signal
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
                return True
            except (ProcessLookupError, PermissionError, OSError):
                os.kill(pid, signal.SIGKILL)
                return True
    except FileNotFoundError:
        logger.warning('taskkill 不可用，回退单进程 kill')
    except subprocess.TimeoutExpired:
        logger.warning('taskkill 超时 pid=%s', pid)
    except Exception as exc:  # noqa: BLE001 - 清理路径不允许抛异常
        logger.warning('杀进程树失败 pid=%s: %s', pid, exc)

    # 兜底：单进程 kill。必须先确认进程仍存活 —— 否则 pid 已被系统复用时会误杀无关进程。
    if not process_alive(pid):
        return False
    try:
        os.kill(pid, 9)
        return True
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# 输出读取线程
# --------------------------------------------------------------------------- #

class _StreamReader(threading.Thread):
    """读取子进程 stdout/stderr，按行回调（二进制读取 + 回退链解码，不丢字）。

    ⚠️ 属性名不能用 `_stop` —— 那会覆盖 ``threading.Thread._stop``，
       导致 ``join()`` 抛 ``TypeError: 'Event' object is not callable``。

    ⚠️ 退出条件只能是 **EOF**，不能因 `_stop_event` 中途 break（P0 修复）。
       历史缺陷：`run()` 曾在循环开头写 ``if self._stop_event.is_set(): break``，
       于是 ``wait()`` → ``_stop_threads()`` 一旦置位，管道里**还没读完的字节
       被整段丢弃**。此时子进程虽已被杀，但内核管道缓冲区里的数据仍然可读，
       线程却已经 break 了。
       后果：大输出引擎（bandit / semgrep 的 JSON）被截断 → 解析失败 →
       漏洞静默不落库，而任务仍被标成 success。
       EOF 由 ``wait()`` 保证：它先 ``_kill_descendants()`` 杀净进程树，
       所有管道写端关闭后 ``readline()`` 立即返回 ``b''``。

    ℹ️ 实时性保留：仍是**读一行回调一行**，不做缓冲攒批；`on_line` 慢只会
       让线程滞后，不会丢数据（滞后由 ``_stop_threads`` 的 join 兜住）。
    """

    def __init__(self, stream, on_line: Callable[[str, str], None], stream_name: str):
        super().__init__(daemon=True, name=f'stream-{stream_name}-{id(stream)}')
        self.stream = stream
        self.on_line = on_line
        self.stream_name = stream_name
        self._stop_event = threading.Event()
        self._closed = False

    def run(self) -> None:
        try:
            while True:
                raw = self.stream.readline()
                if not raw:
                    break  # EOF：写端已全部关闭，残余数据已读完
                text = decode_bytes(raw).rstrip('\r\n')
                if text.strip():
                    self.on_line(self.stream_name, text)
        except (ValueError, OSError):
            pass  # 流已被关闭
        finally:
            self._close_stream()

    def _close_stream(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.stream.close()
        except Exception:  # noqa: BLE001
            pass

    def stop(self) -> None:
        """标记停止请求。

        ⚠️ 只置位、不打断读取 —— 打断会让管道残余丢失（见类 docstring）。
        真正的收尾由 ``_stop_threads`` 的 ``join`` + ``force_close`` 负责。
        """
        self._stop_event.set()

    def force_close(self) -> None:
        """兜底解除阻塞：关闭流句柄，让卡在 `readline()` 的线程抛错退出。

        只在 ``stop()`` + ``join(timeout)`` 之后线程仍未结束时调用 —— 说明
        管道写端还被孙进程持有（``cleanup_descendants_on_finish=False`` 的
        任务类型），等不到 EOF 只能强关。
        """
        self._close_stream()


class _JsonlTailer(threading.Thread):
    """tail ``output.jsonl``：只处理**完整行**，半行留在 buffer 里等下一轮。

    线程退出前会做最后一次读取（把进程刚写完但还没被读到的残余行读完）。
    """

    def __init__(self, path: Path, on_event: Callable[[Dict[str, Any]], None],
                 poll_interval: float = 0.3):
        super().__init__(daemon=True, name=f'jsonl-tailer-{path.parent.name}')
        self.path = Path(path)
        self.on_event = on_event
        self.poll_interval = poll_interval
        # ⚠️ 不能用 `_stop` 命名：会覆盖 threading.Thread._stop 使 join() 崩溃
        self._stop_event = threading.Event()
        self._buffer = ''
        self._offset = 0
        self._seen_file = False

    def _read_new(self) -> str:
        """读取自上次 offset 以来的新内容；文件不存在/被截断时安全处理。"""
        try:
            if not self.path.exists():
                return ''
            size = self.path.stat().st_size
            if size < self._offset:
                self._offset = 0  # 文件被重建（重跑）
            if size == self._offset:
                return ''
            with open(self.path, 'r', encoding='utf-8', errors='replace') as fp:
                fp.seek(self._offset)
                chunk = fp.read()
                self._offset = fp.tell()
            self._seen_file = True
            return chunk
        except OSError:
            return ''

    def _emit_complete_lines(self, chunk: str) -> None:
        self._buffer += chunk
        while '\n' in self._buffer:
            line, self._buffer = self._buffer.split('\n', 1)
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except (ValueError, TypeError):
                logger.debug('跳过无法解析的 JSONL 行: %.120s', line)
                continue
            if isinstance(obj, dict):
                try:
                    self.on_event(obj)
                except Exception as exc:  # noqa: BLE001 - 回调异常不能拖垮 tail 线程
                    logger.exception('消费 JSONL 事件失败: %s', exc)

    def run(self) -> None:
        while True:
            chunk = self._read_new()
            if chunk:
                self._emit_complete_lines(chunk)
            if self._stop_event.is_set():
                # 停止前最后再读一次，避免丢掉进程退出瞬间写入的尾部事件
                tail = self._read_new()
                if tail:
                    self._emit_complete_lines(tail)
                if self._buffer.strip():
                    try:
                        obj = json.loads(self._buffer.strip())
                        if isinstance(obj, dict):
                            self.on_event(obj)
                    except (ValueError, TypeError):
                        pass
                self._buffer = ''
                return
            time.sleep(self.poll_interval)

    def stop(self) -> None:
        self._stop_event.set()


# --------------------------------------------------------------------------- #
# 进程级运行器注册表（B 类任务：视图拉起、可跨请求查询/取消）
# --------------------------------------------------------------------------- #

_RUNNERS: Dict[str, 'LongRunningTaskRunner'] = {}
_RUNNERS_LOCK = threading.Lock()


def register_runner(key: str, runner: 'LongRunningTaskRunner') -> None:
    with _RUNNERS_LOCK:
        _RUNNERS[key] = runner


def unregister_runner(key: str) -> None:
    with _RUNNERS_LOCK:
        _RUNNERS.pop(key, None)


def get_runner(key: str) -> Optional['LongRunningTaskRunner']:
    with _RUNNERS_LOCK:
        return _RUNNERS.get(key)


def active_runner_keys() -> list:
    with _RUNNERS_LOCK:
        return list(_RUNNERS.keys())


def runner_key(module: str, run_id: Union[int, str]) -> str:
    return f'{module}:{run_id}'


# --------------------------------------------------------------------------- #
# 主类
# --------------------------------------------------------------------------- #

class LongRunningTaskRunner:
    """拉起一个外部进程，实时消费其 JSONL 事件，可中断、可超时、能杀干净进程树。

    典型用法（A 类：Celery task 内阻塞等待）::

        runner = LongRunningTaskRunner(cmd, run_dir, on_event=push_to_ws)
        runner.start()
        runner.wait(timeout=3600)
        if runner.status != 'success':
            ...

    典型用法（B 类：视图拉起后立即返回）::

        runner = LongRunningTaskRunner(cmd, run_dir, on_event=push_to_ws)
        runner.start()
        register_runner(runner_key('mqtt', run_id), runner)
    """

    def __init__(
        self,
        cmd: Sequence[str],
        run_dir: Union[str, Path],
        cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
        idle_timeout: Optional[float] = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        graceful_timeout: float = 5.0,
        tail_poll_interval: float = 0.3,
        hide_window: bool = True,
        cleanup_descendants_on_finish: bool = True,
    ):
        if not cmd:
            raise ValueError('cmd 不能为空')
        self.cmd = [str(c) for c in cmd]
        self.run_dir = Path(run_dir)
        self.cwd = cwd or str(self.run_dir)
        self.timeout = timeout
        self.idle_timeout = idle_timeout
        self.graceful_timeout = graceful_timeout
        self.on_event = on_event
        self.tail_poll_interval = tail_poll_interval
        self.hide_window = hide_window and (os.name == 'nt')
        #: 正常结束时是否也清理子进程派生的后代。默认 True —— 孙进程（locust worker
        #: 等）会继承 stdout/stderr 管道，主进程退出后它们若仍在跑，reader 线程会被
        #: 永久阻塞。极少数有意 detach 的场景可传 False。
        self.cleanup_descendants_on_finish = cleanup_descendants_on_finish

        self.env = self._build_env(env)

        self.process: Optional[subprocess.Popen] = None
        self.returncode: Optional[int] = None
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.error: Optional[str] = None

        self._cancelled = False
        self._timed_out = False
        self._launch_failed = False
        self._last_output_at: Optional[float] = None
        self._threads: list = []
        self._output_lock = threading.Lock()
        # Windows 进程树绑定：子进程启动后立即把整棵树纳入 Job，
        # 这样即便主进程先优雅退出，残余的孙进程仍可被 TerminateJobObject 清理。
        self._job = _WinJobObject()
        self.stdout_lines: list = []
        self.stderr_lines: list = []
        self.event_count = 0

    # ---------------- 内部 ---------------- #

    def _build_env(self, extra: Optional[Dict[str, str]]) -> Dict[str, str]:
        env = os.environ.copy()
        # 强制子进程 UTF-8，尽量让输出统一；即便如此仍保留解码回退链
        env['PYTHONUTF8'] = '1'
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONUNBUFFERED'] = '1'
        if extra:
            env.update({str(k): str(v) for k, v in extra.items()})
        return env

    def _emit(self, event: Dict[str, Any]) -> None:
        with self._output_lock:
            self.event_count += 1
            self._last_output_at = time.monotonic()
        if self.on_event:
            try:
                self.on_event(event)
            except Exception as exc:  # noqa: BLE001
                logger.exception('on_event 回调异常，已忽略: %s', exc)

    def _on_stream_line(self, stream_name: str, text: str) -> None:
        with self._output_lock:
            self._last_output_at = time.monotonic()
            (self.stderr_lines if stream_name == 'stderr' else self.stdout_lines).append(text)
        # stdout/stderr 只作兜底日志，结构化数据走 JSONL
        self._emit({'type': EVENT_LOG,
                    'level': 'error' if stream_name == 'stderr' else 'info',
                    'message': text, 'source': 'stdio'})

    # ---------------- 生命周期 ---------------- #

    def start(self) -> None:
        """拉起进程并启动读取线程。"""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / ARTIFACTS_DIRNAME).mkdir(parents=True, exist_ok=True)
        clear_cancel_flag(self.run_dir)

        out_file = self.run_dir / OUTPUT_FILENAME
        # 重跑场景：清空上一轮输出，避免旧事件被重复消费。
        # ⚠️ 注意：这会把「start() 之前」写入的任何事件一并删掉 —— Django 侧若在
        #    start 前推一条「任务已创建」会被静默丢弃。约定：生命周期事件一律在
        #    start() 之后、或由子进程自己写，不要依赖 start 前的 output.jsonl 内容。
        try:
            if out_file.exists():
                out_file.unlink()
        except OSError:
            pass

        kwargs: Dict[str, Any] = dict(
            cwd=self.cwd,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        if os.name != 'nt':
            # P2：让子进程成为独立进程组。否则 POSIX 下 kill_process_tree 的
            # killpg(os.getpgid(pid)) 会拿到父进程（Celery worker）自己的进程组，
            # 把 worker 本人连同同组进程一起杀掉。
            kwargs['start_new_session'] = True
        if self.hide_window:
            kwargs['creationflags'] = _CREATE_NO_WINDOW

        self.started_at = time.time()
        self._last_output_at = time.monotonic()  # idle 判定统一用 monotonic 时钟
        try:
            self.process = subprocess.Popen(self.cmd, **kwargs)
        except (OSError, ValueError) as exc:
            self.finished_at = time.time()
            self.returncode = -1
            self._launch_failed = True
            self.error = f'进程启动失败: {exc}'
            self._job.close()  # 启动失败也释放 Job 句柄，避免进程生命周期内累积泄漏
            self._emit({'type': EVENT_LOG, 'level': 'error', 'message': self.error})
            self._emit({'type': EVENT_STATUS, 'status': STATUS_FAILED})
            return

        # 必须先于任何子进程派生完成 —— Popen 返回时子进程还在加载解释器，
        # 尚来不及 fork/exec 后代，此刻绑定可覆盖整棵树。
        self._job.assign(self.process.pid)

        for stream_name in ('stdout', 'stderr'):
            t = _StreamReader(getattr(self.process, stream_name),
                              self._on_stream_line, stream_name)
            t.start()
            self._threads.append(t)

        tailer = _JsonlTailer(out_file, self._emit, poll_interval=self.tail_poll_interval)
        tailer.start()
        self._threads.append(tailer)
        self._tailer = tailer

    @property
    def pid(self) -> Optional[int]:
        return self.process.pid if self.process else None

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    @property
    def timed_out(self) -> bool:
        return self._timed_out

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    @property
    def duration(self) -> float:
        if self.started_at is None:
            return 0.0
        end = self.finished_at or time.time()
        return round(end - self.started_at, 3)

    @property
    def status(self) -> str:
        """归一化状态：success / failed / cancelled。"""
        # 启动失败（命令不存在等）是「失败」而非「被取消」
        if self._launch_failed:
            return STATUS_FAILED
        if self._cancelled:
            return STATUS_CANCELLED
        if self.returncode is None:
            return 'running'
        if self.returncode < 0:  # 被信号杀死
            return STATUS_CANCELLED
        return STATUS_SUCCESS if self.returncode == 0 else STATUS_FAILED

    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        """阻塞等待进程结束，返回退出码。

        超时 / 空闲超时会主动取消并杀进程树，不会让调用方无限挂起。
        """
        if self.process is None:
            return self.returncode

        deadline = None if timeout is None else time.monotonic() + timeout
        hard_deadline = None if self.timeout is None else time.monotonic() + self.timeout

        while True:
            rc = self.process.poll()
            if rc is not None:
                break
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                self._timed_out = True
                self.cancel(reason='任务超时')
                break
            if hard_deadline is not None and now >= hard_deadline:
                self._timed_out = True
                self.cancel(reason=f'超过硬性超时 {self.timeout}s')
                break
            if self.idle_timeout:
                # 时钟统一用 monotonic，避免系统时钟跳变导致误判僵死（B 小项）
                last = self._last_output_at or 0.0
                if now - last > self.idle_timeout:
                    self._timed_out = True
                    self.cancel(reason=f'空闲超时（{self.idle_timeout}s 无输出，判定僵死）')
                    break
            time.sleep(0.3)

        try:
            self.returncode = self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            kill_process_tree(self.process.pid)
            self.returncode = -1

        self.finished_at = time.time()

        # B1 修复：主进程已退出，但它派生的孙进程（locust worker 等）可能仍持有
        # stdout/stderr 管道，让 reader 线程永远阻塞在 readline、join 白等 6 秒。
        # 先杀后代逼管道 EOF，再停线程就很快。
        if self.cleanup_descendants_on_finish:
            self._kill_descendants()

        self._stop_threads()
        self._job.close()  # 释放 Job 句柄（任务生命周期结束）
        return self.returncode

    def _stop_threads(self, drain_timeout: float = 5.0) -> None:
        """停止全部读取线程，并保证管道残余被读完。

        顺序**必须先 stop 后 join**（B1 教训）：若先 join 再 stop，孙进程继承管道
        会让 reader 永远阻塞在 readline，join 白等超时。

        P0 修复：reader 改为**读到 EOF 才退出**（否则会丢弃管道残余、截断 stdout
        导致结果静默丢失）。常规路径下调用方已先 ``_kill_descendants()``，
        写端全关 → EOF 立刻到达 → join 毫秒级返回；只有写端仍被孙进程持有时，
        才由 ``force_close()`` 强关句柄解除阻塞。

        :param drain_timeout: 等待 reader 读完残余的单线程上限（秒）。进程已死，
            正常只需读完内核管道缓冲区，给 5s 极其宽裕；超时才走强关兜底。
        """
        tailer = getattr(self, '_tailer', None)
        if tailer:
            tailer.stop()
        for t in self._threads:
            t.stop()
        for t in self._threads:
            t.join(timeout=drain_timeout)
        # 兜底：仍在跑说明 EOF 等不到（管道写端被孙进程持有），关流强制解除阻塞
        for t in self._threads:
            if t.is_alive() and hasattr(t, 'force_close'):
                t.force_close()
        for t in self._threads:
            if t.is_alive():
                t.join(timeout=2)

    def _kill_descendants(self) -> None:
        """杀掉子进程及其整棵后代树，不抛异常。

        - 优先 Job Object：即便主进程已优雅退出（taskkill /T 遍历不到树）仍能杀净。
        - 主进程仍存活时（Job 未绑定 / terminate 未生效）回退 ``kill_process_tree``。
        """
        pid = self.pid
        if self._job.assigned:
            self._job.terminate()
        if pid and self.process is not None and self.process.poll() is None:
            # 主进程仍存活：Job 没绑上或 terminate 没生效，用 taskkill 兜底
            kill_process_tree(pid)

    def cancel(self, graceful_timeout: Optional[float] = None, reason: str = '') -> None:
        """请求取消：写 CANCEL 哨兵 → 优雅等待 → 仍未退出则杀进程树。"""
        if self.process is None:
            self._cancelled = True
            return

        self._cancelled = True
        if reason:
            self._emit({'type': EVENT_LOG, 'level': 'warn', 'message': reason})

        # 1) 写哨兵文件，让子进程有机会自行收尾（落库、关连接）
        request_cancel_at = self.run_dir / CANCEL_FILENAME
        try:
            request_cancel_at.write_text(str(time.time()), encoding='utf-8')
        except OSError:
            pass
        self._emit({'type': EVENT_STATUS, 'status': STATUS_CANCELLED})

        # 2) 优雅退出宽限
        grace = self.graceful_timeout if graceful_timeout is None else graceful_timeout
        waited = 0.0
        while waited < grace:
            if self.process.poll() is not None:
                break
            time.sleep(0.2)
            waited += 0.2

        # 3) 清进程树。
        #    B2 教训：available 只表示 Job 句柄创建成功，不代表 assign 成功过；
        #    空 Job 的 terminate() 返回 True 但什么都不杀。这里用 assigned 判断，
        #    且主进程仍存活时兜底 taskkill，绝不静默放过。
        self._kill_descendants()

        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        if self.returncode is None:
            self.returncode = self.process.returncode if self.process.returncode is not None else -1

        # 4) 进程已结束，停掉 tailer / reader 并 flush 残余事件。否则子进程退出前
        #    刚写入的「收到 CANCEL，优雅退出」等最后几行，会被异步 tailer 延迟读到，
        #    调用方立即读 events 会漏掉（与 wait() 的收尾语义保持一致）。
        self._stop_threads()

    def stdout_text(self) -> str:
        with self._output_lock:
            return '\n'.join(self.stdout_lines)

    def stderr_text(self) -> str:
        with self._output_lock:
            return '\n'.join(self.stderr_lines)


# --------------------------------------------------------------------------- #
# 单测辅助：造一个会写 JSONL 的假子进程脚本
# --------------------------------------------------------------------------- #

FAKE_CHILD_SCRIPT = r'''
import json, os, sys, time

out = sys.argv[1]
mode = sys.argv[2] if len(sys.argv) > 2 else "normal"

def emit(ev):
    ev.setdefault("ts", time.time())
    with open(out, "a", encoding="utf-8") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        f.flush()

cancel_file = os.path.join(os.path.dirname(out), "CANCEL")

emit({"type": "log", "level": "info", "message": "子进程启动 中文测试"})
emit({"type": "progress", "percent": 0, "stage": "start"})

if mode in ("spawn_child", "spawn_child_finish"):
    # 派生一个孙进程，用于验证进程树被杀干净
    child = os.path.join(os.path.dirname(out), "grandchild.pid")
    code = "import os,time;open(r'%s','w').write(str(os.getpid()));time.sleep(300)" % child
    import subprocess
    p = subprocess.Popen([sys.executable, "-c", code])
    emit({"type": "log", "message": "已派生孙进程 pid=%d" % p.pid})

deadline = time.time() + 300
i = 0
while time.time() < deadline:
    if os.path.exists(cancel_file):
        emit({"type": "log", "message": "收到 CANCEL，优雅退出"})
        emit({"type": "status", "status": "cancelled"})
        sys.exit(0)
    i += 1
    emit({"type": "progress", "percent": min(i * 10, 100)})
    emit({"type": "sample", "data": {"i": i}})
    if mode == "finish" and i >= 3:
        break
    if mode == "spawn_child_finish" and i >= 3:
        # 主进程正常退出，孙进程仍持有管道 → 验证「正常结束」路径也清理后代
        break
    if mode == "hang":
        time.sleep(3600)
    if mode == "crash" and i >= 2:
        sys.exit(3)
    time.sleep(0.4)

emit({"type": "done", "summary": {"count": i}})
sys.exit(0 if mode != "fail" else 7)
'''.strip()


def write_fake_child_script(target_dir: Union[str, Path]) -> Path:
    """把假子进程脚本写到临时目录，返回路径（单测用）。"""
    p = Path(target_dir) / '_fake_child.py'
    p.write_text(FAKE_CHILD_SCRIPT, encoding='utf-8')
    return p


def make_temp_run_dir(prefix: str = 'run_') -> Path:
    """创建一个临时运行目录（单测用，不依赖 settings.TASK_RUNS_ROOT）。"""
    return Path(tempfile.mkdtemp(prefix=prefix))
