#!/usr/bin/env python3
"""Entrypoint for the separate public Twitch VOD archive web page."""

from twitch_dvr.public.app import run_public_server

if __name__ == "__main__":
    run_public_server()
