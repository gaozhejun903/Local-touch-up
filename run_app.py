"""LocalRetouch 桌面应用启动入口。

开发运行：python run_app.py
自检运行：python run_app.py --selftest <输出json路径>
"""
import sys

from app.main import main

if __name__ == "__main__":
    sys.exit(main())
