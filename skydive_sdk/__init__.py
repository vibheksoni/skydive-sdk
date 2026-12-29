"""Skydive SDK: drive the patched Skydive desktop overlay from Python.

    from skydive_sdk import Skydive

    sky = Skydive()
    sky.start()
    sky.screenshot().save("screen.png")
"""
from .client import NotConnected, Refused, Skydive, SkydiveError, UserInput, call

__all__ = ["Skydive", "SkydiveError", "NotConnected", "Refused", "UserInput", "call"]
