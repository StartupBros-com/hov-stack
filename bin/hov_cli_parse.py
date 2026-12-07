"""Argparse helpers shared by the data-source CLIs.

These bodies were copied verbatim out of fal_api, stripe_api, supabase_api,
and discord_cli. The usage strings are part of the contract.
"""
from __future__ import annotations

import argparse
from pathlib import Path


def bounded_int(low, high):
    def parse(value):
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"must be an integer from {low} to {high}") from None
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"must be an integer from {low} to {high}")
        return number
    return parse


def pair(value):
    key, sep, val = value.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError("must be key=value")
    return key, val


def _read(path, maximum):
    try:
        with Path(path).open("rb") as handle:
            data = handle.read(maximum + 1)
        if len(data) > maximum:
            return None
        return data.decode("utf-8")
    except (OSError, UnicodeError):
        return None
