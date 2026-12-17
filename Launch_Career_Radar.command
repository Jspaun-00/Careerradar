#!/bin/bash
# Career Radar v4.0 - Desktop Launcher
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$DIR"

echo "=================================================="
echo "🎯 Starting Career Radar v4.0 (Enterprise Radar)..."
echo "=================================================="

# Check if server is already running on port 8050
if /usr/sbin/lsof -Pi :8050 -sTCP:LISTEN -t >/dev/null 2>&1 ; then
    echo "⚡ Career Radar is already running on http://127.0.0.1:8050"
else
    echo "🚀 Launching Career Radar server in background..."
    /usr/bin/python3 -c "
import subprocess, os, sys
venv_python = os.path.abspath('.venv/bin/python3')
py = venv_python if os.path.exists(venv_python) else sys.executable
with open('server.log', 'a') as f:
    subprocess.Popen([py, '-u', 'app.py'], stdout=f, stderr=f, stdin=subprocess.DEVNULL, start_new_session=True)
"
    sleep 2
fi

echo "🌐 Opening Dashboard in default browser..."
/usr/bin/open "http://127.0.0.1:8050"

echo "✅ Ready! Dashboard opened at http://127.0.0.1:8050"
