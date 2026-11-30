
import json
import socket
from clock import clock_status, describe, now_iso

from cms6000_protocol import StreamParser, summary

HOST = "0.0.0.0"
PORT = 515  # Experimental port, not confirmed for CMS6000

RAW_FILE = "cms6000_raw.bin"          # raw byte stream, same as before
LOG_FILE = "cms6000_messages.jsonl"   # one decoded message per line, with receive time
SHOW_KEEPALIVE = False

server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

server.bind((HOST, PORT))
server.listen(5)

print(describe(clock_status()))
print(f"CMS6000 TCP Server listening on port {PORT}")
print("Waiting for patient monitor connection...")


def to_json(msg, timestamp, addr):
    record = {"time": timestamp, "source": addr[0]}
    for key, value in msg.items():
        record[key] = value.hex(" ") if isinstance(value, bytes) else value
    return json.dumps(record, ensure_ascii=False)


try:
    while True:
        conn, addr = server.accept()
        print(f"Connected: {addr}")
        parser = StreamParser()  # framing state is per connection

        with conn, open(RAW_FILE, "ab") as raw, open(LOG_FILE, "a", encoding="utf-8") as log:
            while True:
                data = conn.recv(4096)

                if not data:
                    break

                timestamp = now_iso()
                raw.write(data)

                for msg in parser.feed(data):
                    log.write(to_json(msg, timestamp, addr) + "\n")
                    if msg["type"] != "keepalive" or SHOW_KEEPALIVE:
                        print(f"[{timestamp}] {summary(msg)}")

                raw.flush()
                log.flush()

        if parser.buf:
            print(f"Disconnected with {len(parser.buf)} bytes of an incomplete message")
        print(f"Disconnected: {addr}")

except KeyboardInterrupt:
    print("\nServer stopped.")

finally:
    server.close()
