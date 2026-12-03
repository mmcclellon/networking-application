import socket
import threading
import json
import ssl
import os
import configparser
import time

from database.database import init_db, create_user, get_user
from server.auth import new_salt, hash_password, verify_password, is_valid_username, is_valid_password

from database.auctions import (
    init_auction_tables,
    create_auction,
    list_auctions,
    place_bid,
    get_bid_history,
    close_auction
)

# Settings are read from config.ini in the project root folder
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
config = configparser.ConfigParser()
if not config.read(os.path.join(PROJECT_ROOT, 'config.ini'), encoding='utf-8'):
    raise SystemExit(f'config.ini not found in {PROJECT_ROOT}')

HOST = config.get('server', 'host')
PORT = config.getint('server', 'port')
CERT_FILE = os.path.join(PROJECT_ROOT, config.get('server', 'cert_file'))
KEY_FILE = os.path.join(PROJECT_ROOT, config.get('server', 'key_file'))

# Seconds a new connection gets to finish the TLS handshake before it is dropped
HANDSHAKE_TIMEOUT = 10

# Maximum inactivity after a successful TLS connection
CLIENT_IDLE_TIMEOUT = 30

# Every message type the server understands
KNOWN_MESSAGES = {
    'PING', 
    'REGISTER', 
    'LOGIN', 
    'LOGOUT',
    'CREATE_AUCTION',
    'LIST_AUCTIONS',
    'PLACE_BID',
    'BID_HISTORY',
    'CLOSE_AUCTION'
}

# Message types allowed BEFORE logging in. Everything else requires LOGIN first.
PUBLIC_MESSAGES = {'PING', 'REGISTER', 'LOGIN'}

# Usernames that are logged in right now. Shared by all client threads,
# so always hold online_users_lock while reading or changing it.
online_users = set()
online_users_lock = threading.Lock()

def failure(message_type, code, text):
    # Builds a failure reply
    return {"type": message_type, "code": code, "message": text}

def get_credentials(request):
    # Returns (username, password), or (None, None) if either is missing, empty, or not a string
    username = request.get('username')
    password = request.get('password')

    if not isinstance(username, str) or not isinstance(password, str) or not username or not password:
        return None, None

    return username, password

def handle_register(request):
    username, password = get_credentials(request)

    if username is None:
        return failure('REGISTER_FAILED', 'MISSING_FIELDS', 'username and password are required')

    if not is_valid_username(username):
        return failure('REGISTER_FAILED', 'INVALID_USERNAME', 'Username must be 3-20 letters, digits or underscores')

    if not is_valid_password(password):
        return failure('REGISTER_FAILED', 'WEAK_PASSWORD', 'Password must be 8-128 characters')

    salt = new_salt()
    password_hash = hash_password(password, salt)

    # Stored as hex text. create_user returns False if the username is taken.
    if not create_user(username, password_hash.hex(), salt.hex()):
        return failure('REGISTER_FAILED', 'USERNAME_TAKEN', 'That username is already taken')

    return {"type": "REGISTER_SUCCESS", "username": username}

def handle_login(request, current_user):
    # Returns (response, username). username is None if the login failed.
    if current_user is not None:
        return failure('LOGIN_FAILED', 'ALREADY_LOGGED_IN', f'You are already logged in as {current_user}'), None

    username, password = get_credentials(request)

    if username is None:
        return failure('LOGIN_FAILED', 'MISSING_FIELDS', 'username and password are required'), None

    user = get_user(username)

    # Same reply for "no such user" and "wrong password", so nobody can probe which usernames exist
    if user is None or not verify_password(password, user['salt'], user['password_hash']):
        return failure('LOGIN_FAILED', 'INVALID_CREDENTIALS', 'Invalid username or password'), None

    username = user['username']  # use the spelling stored in the database

    with online_users_lock:
        if username in online_users:
            return failure('LOGIN_FAILED', 'ALREADY_LOGGED_IN', f'{username} is already logged in on another client'), None
        online_users.add(username)

    return {"type": "LOGIN_SUCCESS", "username": username}, username


def handle_auction_request(request, current_user):
    message_type = request["type"]

    # current_user is the username from the logged-in session
    user = get_user(current_user)

    if user is None:
        return failure(
            "ERROR",
            "USER_NOT_FOUND",
            "Authenticated user not found"
        )
    
    user_id = user["id"]

    try:
        if message_type == "CREATE_AUCTION":
            auction_id = create_auction(
                seller_id=user_id,
                title=request["title"],
                starting_price=request["starting_price"]
            )

            return {
                "type": "AUCTION_CREATED",
                "auction_id": auction_id
            }
        
        elif message_type == "LIST_AUCTIONS":
            auctions = list_auctions()

            return {
                "type": "AUCTION_LIST",
                "auctions": auctions
            }
        
        elif message_type == "PLACE_BID":
            bid_id = place_bid(
                auction_id=request["auction_id"],
                bidder_id=user_id,
                amount=request["amount"]
            )

            return {
                "type": "BID_ACCEPTED",
                "bid_id": bid_id
            }

        elif message_type == "BID_HISTORY":
            history = get_bid_history(
                auction_id=request["auction_id"]
            )

            return {
                "type": "BID_HISTORY",
                "bids": history
            }

        elif message_type == "CLOSE_AUCTION":
            close_auction(
                auction_id=request["auction_id"],
                seller_id=user_id
            )

            return {
                "type": "AUCTION_CLOSED",
                "auction_id": request["auction_id"]
            }

    except KeyError as error:
        return failure(
            "ERROR",
            "MISSING_FIELDS",
            f"Required field missing: {error.args[0]}"
        )

    except (ValueError, TypeError) as error:
        return failure(
            "ERROR",
            "INVALID_REQUEST",
            str(error)
        )


def process_request(request, current_user, address):
    # Works out the reply to one message.
    # Returns response, current_user, close_connection
    if not isinstance(request, dict):
        return failure('ERROR', 'INVALID_JSON', 'Message must be a JSON object'), current_user, False

    message_type = request.get('type')

    if not isinstance(message_type, str) or message_type not in KNOWN_MESSAGES:
        return failure('ERROR', 'UNKNOWN_TYPE', 'Unknown message type'), current_user, False

    if current_user is None and message_type not in PUBLIC_MESSAGES:
        return failure('ERROR', 'NOT_AUTHENTICATED', 'You must LOGIN first'), current_user, False

    if message_type == 'PING':
        return {"type": "PONG"}, current_user, False

    if message_type == 'REGISTER':
        response = handle_register(request)
        print(f'[{address[0]}] REGISTER {request.get("username")!r} -> {response.get("code", "OK")}')
        return response, current_user, False

    if message_type == 'LOGIN':
        response, username = handle_login(request, current_user)
        if username is not None:
            current_user = username
        print(f'[{address[0]}] LOGIN {request.get("username")!r} -> {response.get("code", "OK")}')
        return response, current_user, False

    if message_type in {
        'CREATE_AUCTION',
        'LIST_AUCTIONS',
        'PLACE_BID',
        'BID_HISTORY',
        'CLOSE_AUCTION'
    }:
        response = handle_auction_request(
            request,
            current_user
        )

        return response, current_user, False

    # LOGOUT: reply GOODBYE, then handle_client closes the connection
    print(f'[{address[0]}] LOGOUT {current_user!r}')
    return {"type": "GOODBYE"}, current_user, True


def handle_client(connection, address):
    print(f'Connected: {address}')

    current_user = None

    # Keep track of the most recent client activity
    last_activity = [time.monotonic()]
    activity_lock = threading.Lock()

    # Signals the monitoring thread to stop
    stop_event = threading.Event()

    def monitor_inactivity():
        while not stop_event.wait(1):
            with activity_lock:
                idle_time = (
                    time.monotonic() - last_activity[0]
                )

            if idle_time >= CLIENT_IDLE_TIMEOUT:
                print(
                    f'Client {address} timed out '
                    f'after {idle_time:.1f} seconds'
                )

                # Wake up the blocking readline() by shutting down the connection.
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

                break

    monitor_thread = threading.Thread(
        target=monitor_inactivity,
        daemon=True
    )
    monitor_thread.start()

    try:
        with connection:
            with connection.makefile(
                "r",
                encoding="utf-8",
                errors="replace"
            ) as reader:

                while True:
                    try:
                        message = reader.readline()

                        if not message:
                            break

                        # Reset timer after a complete message.
                        with activity_lock:
                            last_activity[0] = time.monotonic()

                        request = json.loads(message)

                        response, current_user, close_connection = (
                            process_request(
                                request,
                                current_user,
                                address
                            )
                        )

                        response_json = (
                            json.dumps(response) + "\n"
                        )

                        connection.sendall(
                            response_json.encode("utf-8")
                        )

                        if close_connection:
                            break

                    except json.JSONDecodeError:
                        response = {
                            "type": "ERROR",
                            "message": "Invalid JSON"
                        }

                        try:
                            connection.sendall(
                                (
                                    json.dumps(response) + "\n"
                                ).encode("utf-8")
                            )
                        except OSError:
                            break

                    except (ConnectionError, OSError):
                        print(f'Connection lost: {address}')
                        break

                    except Exception as error:
                        print(
                            f'Error handling message from '
                            f'{address}: {error!r}'
                        )

                        response = {
                            "type": "ERROR",
                            "code": "SERVER_ERROR",
                            "message":
                                "Server could not process that message"
                        }

                        try:
                            connection.sendall(
                                (
                                    json.dumps(response) + "\n"
                                ).encode("utf-8")
                            )
                        except OSError:
                            break

    finally:
        # Stop the inactivity monitor.
        stop_event.set()
        monitor_thread.join(timeout=2)

        # Remove the client from the logged-in users.
        if current_user is not None:
            with online_users_lock:
                online_users.discard(current_user)

        print(f'Disconnected: {address}')


def create_tls_context():
    # TLS encrypts every message and detects any change to it in transit
    # The certificate proves to clients that they are talking to the real SOLD! server.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2  # refuse old, insecure SSL/TLS versions
    try:
        context.load_cert_chain(CERT_FILE, KEY_FILE)
    except FileNotFoundError:
        raise SystemExit(f'TLS certificate or key not found ({CERT_FILE}, {KEY_FILE}). See "Set up TLS" in the README.')
    return context

def handle_secure_client(raw_connection, address, tls_context):
    # Runs in the client's own thread: does the TLS handshake, then passes the encrypted
    # connection to handle_client. Doing the handshake here instead of in the accept loop
    # means a slow or non-TLS client cannot stop other clients from connecting.
    raw_connection.settimeout(HANDSHAKE_TIMEOUT)
    try:
        connection = tls_context.wrap_socket(raw_connection, server_side=True)
    except (ssl.SSLError, OSError) as error:
        print(f'TLS handshake failed with {address}: {error}')
        raw_connection.close()
        return

    # Handshake done. A read that waits longer than CLIENT_IDLE_TIMEOUT raises TimeoutError, so a crashed or
    # silent client is disconnected and logged out (works on Windows, where shutdown() alone does not wake the read)
    connection.settimeout(CLIENT_IDLE_TIMEOUT)
    handle_client(connection, address)



def start_server():
    init_db()
    init_auction_tables()

    tls_context = create_tls_context()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        
        server.bind((HOST, PORT))

        server.listen(5)

        print(f'SOLD! server starting on port {PORT} (TLS enabled)')

        while True:
            connection, address = server.accept()

            client_thread = threading.Thread(
                target=handle_secure_client,
                args=(connection, address, tls_context),
                daemon=True
            )

            client_thread.start()

if __name__ == '__main__':
    start_server()