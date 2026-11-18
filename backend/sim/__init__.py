"""Fake robot: a simulator that speaks the real protocol on localhost."""

from backend.sim.fake_robot import FakeRobot
from backend.sim.faults import (
    EchoStyle,
    Faults,
    IkFailureMode,
    MultiClientPolicy,
    ServoJReply,
    TcpModeFault,
)
from backend.sim.records import FakeRobotConfig, FakeRobotSnapshot, PortName, ReceivedCommand

__all__ = [
    "EchoStyle",
    "FakeRobot",
    "FakeRobotConfig",
    "FakeRobotSnapshot",
    "Faults",
    "IkFailureMode",
    "MultiClientPolicy",
    "PortName",
    "ReceivedCommand",
    "ServoJReply",
    "TcpModeFault",
]
