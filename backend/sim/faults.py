"""Failure-injection switches and the enums used by the fake robot's configuration."""

from __future__ import annotations

import threading
from enum import Enum

__all__ = [
    "EchoStyle",
    "Faults",
    "IkFailureMode",
    "MultiClientPolicy",
    "ServoJReply",
    "TcpModeFault",
]


GRIPPER_SILENT_MODES = ("off", "error", "timeout")


class TcpModeFault(Enum):
    """How the dashboard port behaves when the controller is "not in TCP mode"."""

    NONE = "none"
    CLOSE_ON_CONNECT = "close_on_connect"
    ERROR_REPLY = "error_reply"
    ERROR_REPLY_BARE = "error_reply_bare"


class MultiClientPolicy(Enum):
    """What happens when a connection arrives while another is open on the same port."""

    ALLOW = "allow"
    CLOSE_NEW = "close_new"
    DROP_OLD = "drop_old"


class EchoStyle(Enum):
    """How the echo at the end of a reply is spelled."""

    EXACT = "exact"
    NORMALISED = "normalised"


class IkFailureMode(Enum):
    """What an InverseSolution failure does besides the error reply."""

    ERROR_ONLY = "error_only"
    ERROR_AND_ALARM = "error_and_alarm"


class ServoJReply(Enum):
    """Whether the motion port answers ServoJ (the guide says no; prior work reported yes)."""

    NONE = "none"
    OK = "ok"


class Faults:
    """Switches for failure injection (fake-robot.md section 6).

    Assign attributes at any time from the test thread; the servers read the current value each
    time they need it. Names in sets and dictionary keys are lower-case command names; the key
    ``"*"`` means every command.
    """

    def __init__(self) -> None:
        object.__setattr__(self, "_counter_lock", threading.Lock())
        object.__setattr__(self, "_ik_calls", 0)
        object.__setattr__(self, "_ik_jump_calls", 0)
        object.__setattr__(self, "_servoj_calls", 0)
        object.__setattr__(self, "_close_calls", 0)
        self.reset()

    def reset(self) -> None:
        """Restore every attribute to its default."""
        # dashboard
        self.tcp_mode: TcpModeFault = TcpModeFault.NONE
        self.reply_delay_s: float = 0.0
        self.reply_delay_by_command: dict[str, float] = {}
        self.silent_commands: frozenset[str] = frozenset()
        self.close_on_commands: frozenset[str] = frozenset()
        # how many commands in all get the close of `close_on_commands` (None: every one)
        self.close_on_commands_count: int | None = None
        self.raw_reply_by_command: dict[str, bytes] = {}
        self.reply_trickle_interval_s: float = 0.0
        self.error_id_by_command: dict[str, int] = {}
        self.echo_style: EchoStyle = EchoStyle.EXACT
        self.reply_suffix: bytes = b""
        self.error_id_list_spaces: bool = False
        self.dashboard_multi_client: MultiClientPolicy = MultiClientPolicy.ALLOW
        self.ik_failure: IkFailureMode = IkFailureMode.ERROR_ONLY
        self.ik_fail_always: bool = False
        self.ik_fail_after_calls: int | None = None
        self.fk_offset_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.ik_joint_offset_deg: float = 0.0
        self.kinematics_delay_s: float = 0.0
        # from the second InverseSolution on: the elbow-flipped configuration
        self.ik_other_branch: bool = False
        # kinematics failure modes (M5)
        self.fk_fail_always: bool = False
        self.ik_jump_after_calls: int | None = None
        self.ik_jump_deg: float = 20.0
        self.ik_other_alarm: int | None = None
        self.quaternion_offset_deg: float = 0.0
        # motion port and the ServoJ follower (M5)
        self.servoj_reply: ServoJReply = ServoJReply.NONE
        self.servoj_error_after: int | None = None
        # how many ServoJ in a row get the error from `servoj_error_after` on (None: all)
        self.servoj_error_count: int | None = None
        # an error reply of `servoj_error_after` is sent this long after its ServoJ was read, by a
        # thread of its own; the port goes on reading meanwhile (replies that come late)
        self.servoj_error_reply_delay_s: float = 0.0
        self.follower_tau_factor: float = 1.0
        self.follower_delay_s: float = 0.0
        self.follower_frozen: bool = False
        self.follower_ignores_stop_hold: bool = False
        self.motion_no_read: bool = False
        # feedback
        self.feedback_silent: bool = False
        self.feedback_stop_after_packets: int | None = None
        self.feedback_junk_prefix_bytes: int = 0
        self.feedback_corrupt_every: int | None = None
        self.feedback_bad_size_every: int | None = None
        self.feedback_multi_client: MultiClientPolicy = MultiClientPolicy.ALLOW
        self.feedback_pause_s: float = 0.0
        self.feedback_delay_s: float = 0.0
        # each packet also waits a further time drawn uniformly from 0 to this, in order
        # (a later packet never overtakes an earlier one): a jittery feedback latency
        self.feedback_jitter_s: float = 0.0
        self.feedback_first_packet_hold_s: float = 0.0
        self.feedback_timestamp_frozen: bool = False
        # while set, every packet sent is a byte-for-byte copy of the last one built before it
        # was set (the arm goes on moving; the packets say nothing new), on time
        self.feedback_repeat: bool = False
        # one-shot: from the next packet on, the controller's timestamps run this many ms ahead
        # (packets are still delivered on time; only their own clock has a gap), then it reads 0
        self.feedback_timestamp_jump_ms: int = 0
        # power, enable, alarms (fake-robot.md section 8)
        self.power_on_reply_delayed: bool = False
        self.enable_ignored: bool = False
        self.enable_raises_alarms: tuple[int, ...] = ()
        self.queue_stopped_after_enable: bool = False
        self.payload_not_reported: bool = False
        self.disable_closes_connection: bool = False
        self.disable_ignored: bool = False
        self.reset_ignored: bool = False
        self.reset_stops_queue: bool = False
        self.persistent_alarms: frozenset[int] = frozenset()
        # drag mode and Modbus masters (fake-robot.md 9)
        self.start_drag_ignored: bool = False
        self.stop_drag_ignored: bool = False
        self.start_drag_delay_s: float = 0.0
        self.drag_mode_not_reported: bool = False
        self.modbus_create_fails: bool = False
        # BOARD.md ruling 129(j): a dashboard connection that closes frees the masters it created
        # (the other plausible behaviour; by default they survive every disconnect)
        self.modbus_masters_freed_on_disconnect: bool = False
        # the gripper (fake-robot.md 9.3)
        self.gripper_first_transaction_fails: bool = False
        self.gripper_silent: str = "off"  # "off", "error" (-1 after 0.2 s) or "timeout" (no reply)
        self.gripper_write_ignored: bool = False
        self.gripper_home_stops_at: int | None = None
        self.gripper_home_never_finishes: bool = False
        self.gripper_home_instant: bool = False
        # field name (as in protocol.md 6.2) -> value written into every packet instead
        self.feedback_field_overrides: dict[str, object] = {}

    def __setattr__(self, name: str, value: object) -> None:
        if name == "gripper_silent" and value not in GRIPPER_SILENT_MODES:
            raise ValueError(f"gripper_silent is one of {GRIPPER_SILENT_MODES}")
        object.__setattr__(self, name, value)
        if name == "ik_fail_after_calls":
            # "the n-th InverseSolution since the value was set": restart the count.
            with self._counter_lock:
                object.__setattr__(self, "_ik_calls", 0)
        elif name == "ik_jump_after_calls":
            with self._counter_lock:
                object.__setattr__(self, "_ik_jump_calls", 0)
        elif name == "servoj_error_after":
            with self._counter_lock:
                object.__setattr__(self, "_servoj_calls", 0)
        elif name == "close_on_commands_count":
            with self._counter_lock:
                object.__setattr__(self, "_close_calls", 0)

    def next_ik_call_number(self) -> int:
        """Count one InverseSolution call and return its number (1, 2, ...)."""
        with self._counter_lock:
            n: int = self._ik_calls + 1
            object.__setattr__(self, "_ik_calls", n)
            return n

    def next_ik_jump_call_number(self) -> int:
        """Count one InverseSolution call for `ik_jump_after_calls` and return its number."""
        with self._counter_lock:
            n: int = self._ik_jump_calls + 1
            object.__setattr__(self, "_ik_jump_calls", n)
            return n

    def take_close_on_command(self) -> bool:
        """Whether a command named in `close_on_commands` gets its close now; counts it if so.

        With `close_on_commands_count` None every one does; with a number only the first that
        many since the value was set, over every dashboard connection.
        """
        with self._counter_lock:
            limit = self.close_on_commands_count
            if limit is None:
                return True
            if self._close_calls >= limit:
                return False
            object.__setattr__(self, "_close_calls", self._close_calls + 1)
            return True

    def next_servoj_call_number(self) -> int:
        """Count one ServoJ for `servoj_error_after` and return its number (1, 2, ...)."""
        with self._counter_lock:
            n: int = self._servoj_calls + 1
            object.__setattr__(self, "_servoj_calls", n)
            return n
