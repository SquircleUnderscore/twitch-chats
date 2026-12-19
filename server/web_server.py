#!/usr/bin/env python3
"""Entrypoint for the Twitch DVR private FastAPI admin panel."""

from twitch_dvr.web.app import run_server

if __name__ == "__main__":
    run_server()
