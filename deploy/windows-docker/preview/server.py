"""单实例转换服务。只接收挂载的 Unix 套接字请求，转换前放弃启动权限。"""
import os
from pathlib import Path
import socket

from office_converter import ConversionError, convert, read_body


def respond(conn):
    conn.settimeout(15)
    try:
        with conn.makefile("rb") as stream:
            line = stream.readline(7)
            if not line.endswith(b"\n") or not line.isascii():
                raise ConversionError("invalid")
            data = read_body(stream)
        result = convert(line[:-1].decode("ascii"), data)
    except ConversionError as exc:
        result = exc.reason.encode("ascii")
    conn.sendall(result)


def main():
    path = Path("/run/preview/office.sock")
    if path.is_socket():
        path.unlink()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        path.chmod(0o666)
        server.listen(2)
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
        while True:
            conn, _ = server.accept()
            with conn:
                try:
                    respond(conn)
                except OSError:
                    # 工作台可能已取消请求，不记录客户文件信息。
                    pass


if __name__ == "__main__":
    main()
