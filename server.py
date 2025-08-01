# server.py (V2 - 带日志记录功能)
import http.server
import socketserver
import os

PORT = 8000

class LoggingRequestHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        # 每次有GET请求，我们都在终端打印出来
        print(f"--- 收到请求 ---")
        print(f"请求路径: {self.path}")
        # 调用父类的方法来实际处理请求
        super().do_GET()

# 切换到脚本所在的目录
web_dir = os.path.dirname(os.path.abspath(__file__))
os.chdir(web_dir)

with socketserver.TCPServer(("", PORT), LoggingRequestHandler) as httpd:
    print("="*50)
    print(f"     带日志的服务器已在端口 {PORT} 启动！")
    print("="*50)
    print("操作指引:")
    print(f"1. 刷新你的浏览器页面: http://localhost:{PORT}")
    print(f"2. 观察这个终端窗口，看打印出了什么信息。")
    httpd.serve_forever()