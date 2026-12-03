import socket
import json
import threading
import time
import getpass
import ssl
import os
import configparser

from decimal import Decimal, InvalidOperation

# Settings are read from config.ini in the project root folder
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
config = configparser.ConfigParser()
if not config.read(os.path.join(PROJECT_ROOT, 'config.ini'), encoding='utf-8'):
    raise SystemExit(f'config.ini not found in {PROJECT_ROOT}')

HOST = config.get('client', 'server_ip')
PORT = config.getint('client', 'server_port')
CA_FILE = os.path.join(PROJECT_ROOT, config.get('client', 'ca_file'))
SERVER_NAME = config.get('client', 'server_name')

HEARTBEAT_INTERVAL = 10
HEARTBEAT_TIMEOUT = 5

def create_tls_context():
    # PROTOCOL_TLS_CLIENT checks the server's certificate and name by default.
    # Only our own server certificate is trusted, so an impostor server is rejected.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2  
    context.load_verify_locations(CA_FILE)
    return context

def dollars_to_cents(value):
    try:
        amount = Decimal(value.strip())
    except InvalidOperation:
        raise ValueError("Please enter a valid dollar amount")

    if not amount.is_finite() or amount <= 0:
        raise ValueError("Amount must be greater than zero")

    cents = amount * 100

    if cents != cents.to_integral_value():
        raise ValueError("Use no more than two decimal places")

    return int(cents)

# Connect to SOLD! server
def start_client():
    stop_event = threading.Event()
    send_lock = threading.Lock()
    heartbeat_lock = threading.Lock()

    last_ping = [None]

    tls_context = create_tls_context()

    # wrap_socket adds TLS: connect() now also does the handshake, and every message after it is encrypted.
    # Do not call settimeout() on this socket: the receiver and sender threads share it, which is only safe in blocking mode.
    with tls_context.wrap_socket(socket.socket(socket.AF_INET, socket.SOCK_STREAM), server_hostname=SERVER_NAME) as client:
        client.connect((HOST, PORT))
        print(f'Connected to SOLD! server ({client.version()} encrypted)')

        def send_message(message):
            message_json = json.dumps(message) + "\n"

            with send_lock:
                client.sendall(message_json.encode("utf-8"))
        
        def receive_message():
            try:
                with client.makefile("r", encoding="utf-8") as reader:  
                    while not stop_event.is_set():
                        response = reader.readline()

                        if not response:
                            print("\nServer disconnected")
                            break

                        data = json.loads(response)

                        if data.get("type") == "PONG":
                            with heartbeat_lock:
                                last_ping[0] = None
                            print("\nHeartbeat received: PONG")

                        else:
                            print("\nServer response:", data)

            except (OSError, ConnectionError, ValueError) as error:
                if not stop_event.is_set():
                    print("\nConnection error:", error)
            
            finally:
                stop_event.set()

        def send_heartbeat():
            while not stop_event.wait(HEARTBEAT_INTERVAL):

                with heartbeat_lock:
                    if last_ping[0] is not None:
                        continue

                    last_ping[0] = time.monotonic()

                try:
                    send_message({"type": "PING"})
                    print("\nHeartbeat sent: PING")
                
                except OSError:
                    print("\nUnable to send heartbeat.")
                    stop_event.set()
                    break
                
                if stop_event.wait(HEARTBEAT_TIMEOUT):
                    break

                with heartbeat_lock:
                    timed_out = (last_ping[0] is not None and time.monotonic() - last_ping[0] >= HEARTBEAT_TIMEOUT)

                if timed_out:
                    print("\nHeartbeat timed out. Server is unresponsive")
                    stop_event.set()
                    break
                
        receiver_thread = threading.Thread(target=receive_message, daemon=True)

        heartbeat_thread = threading.Thread(target=send_heartbeat, daemon=True)

        receiver_thread.start()
        heartbeat_thread.start()

        try:
            while not stop_event.is_set():
                command = input(
                    "\nEnter command (REGISTER, LOGIN, PING, " 
                    "CREATE_AUCTION, LIST_AUCTIONS, PLACE_BID, "
                    "BID_HISTORY, CLOSE_AUCTION, LOGOUT, QUIT): "
                ).strip().upper()

                if command == 'QUIT':
                    print('Disconnecting from the server...')
                    break
                
                if stop_event.is_set():
                    break

                valid_commands = {
                    "REGISTER",
                    "LOGIN",
                    "PING",
                    "CREATE_AUCTION",
                    "LIST_AUCTIONS",
                    "PLACE_BID",
                    "BID_HISTORY",
                    "CLOSE_AUCTION",
                    "LOGOUT"
                }

                if command not in valid_commands:
                    print("Unknown command. Please try again.")
                    continue

                message = {"type": command}

                try:
                    if command in ('REGISTER', 'LOGIN'):
                        message["username"] = input('Username: ').strip()
                        message["password"] = getpass.getpass('Password: ')
                    
                    elif command == "CREATE_AUCTION":
                        message["title"] = input("Auction title: ").strip()
                        message["starting_price"] = dollars_to_cents(
                            input("Starting price ($): ")
                        )
                    
                    elif command == "PLACE_BID":
                        message["auction_id"] = int(input("Auction ID: "))
                        message["amount"] = dollars_to_cents(
                            input("Bid amount ($): ")
                        )
                    
                    elif command in ("BID_HISTORY", "CLOSE_AUCTION"):
                        message["auction_id"] = int(
                            input("Auction ID: ")
                        )

                    #LIST_AUCTIONS and PING need no extra fields
                except ValueError as error:
                    print("Invalid input:", error)
                    continue

                if stop_event.is_set():
                    break

                try:
                    send_message(message)
                    
                except OSError:
                    print('Unable to send message.')
                    break

        except (KeyboardInterrupt, EOFError):
            print("\nClient stopping")
        
        finally:
            stop_event.set()

            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            
    print("Disconnected from SOLD! server.")

if __name__ == '__main__':
    try:
        start_client()
    except ssl.SSLCertVerificationError as error:
        print(f'Refusing to connect: the server certificate could not be verified ({error.verify_message}).')
    except FileNotFoundError:
        print(f'Server certificate not found: {CA_FILE}. Copy certs/server.crt from the server machine.')
    except OSError as error:
        print(f'Could not connect to the SOLD! server at {HOST}:{PORT} ({error})')