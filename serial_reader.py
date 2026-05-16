import serial
import threading
import queue


class SerialReader:
    def __init__(self, port: str = "/dev/ttyACM0", baudrate: int = 115200):
        self.port = port
        self.baudrate = baudrate
        self.serial = None
        self.thread = None
        self.running = False
        self.data_queue = queue.Queue()
        self.bytes_received = 0

    def start(self):
        self.serial = serial.Serial(
            port=self.port,
            baudrate=self.baudrate,
            timeout=0.1
        )
        self.serial.reset_input_buffer()
        self.running = True
        self.bytes_received = 0
        self.thread = threading.Thread(target=self._read_loop, daemon=True)
        self.thread.start()

    def _read_loop(self):
        buffer = bytearray()
        while self.running:
            try:
                if self.serial.in_waiting > 0:
                    data = self.serial.read(self.serial.in_waiting)
                    buffer.extend(data)
                    self.bytes_received += len(data)
                    
                    if len(buffer) > 10000:
                        buffer = buffer[-5000:]
                
                while len(buffer) >= 4:
                    start = -1
                    for i in range(len(buffer) - 1):
                        if buffer[i] == 0xff and buffer[i+1] == 0xff:
                            start = i
                            break
                    
                    if start == -1:
                        buffer = bytearray()
                        break
                    
                    if start > 0:
                        buffer = buffer[start:]
                    
                    if len(buffer) < 4:
                        break
                    
                    end = -1
                    for i in range(2, len(buffer) - 1):
                        if buffer[i] == 0xff and buffer[i+1] == 0xff:
                            end = i
                            break
                    
                    if end == -1:
                        break
                    
                    packet = bytes(buffer[2:end])
                    buffer = buffer[end:]
                    self.data_queue.put(packet)
                    
            except Exception:
                pass

    def stop(self):
        self.running = False
        if self.serial and self.serial.is_open:
            self.serial.close()

    def get_all(self):
        packets = []
        while True:
            try:
                packets.append(self.data_queue.get_nowait())
            except queue.Empty:
                break
        return packets
