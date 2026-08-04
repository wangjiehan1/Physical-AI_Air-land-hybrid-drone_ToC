"""Run control_server.py's UI standalone, no camera/maix needed.

Open http://localhost:8080 after starting this.
"""

import time

from control_server import FollowState, start_control_server

state = FollowState()
start_control_server(state)
print("Open http://localhost:8080 -- Ctrl+C to stop")
while True:
    time.sleep(1)
