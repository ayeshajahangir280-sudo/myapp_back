#!/usr/bin/env python
import os
import sys

if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    from django.core.management import execute_from_command_line
    from django.core.management.commands.runserver import Command as runserver

    # One fixed address for this project, so plain `runserver` matches the app (lib/config.dart).
    runserver.default_addr = "127.0.0.1"
    runserver.default_port = "8000"

    execute_from_command_line(sys.argv)
