# SOLD! performance test
# Measures how fast the server answers, over the same TLS connection the real client uses.
#
# Run from the project root folder while the server is running:
#     python tests/performance_test.py
#
# It reads the [client] section of config.ini, so it can run on a different machine than the server.
# Log in with an account that is NOT logged in on another client.

import configparser
import getpass
import json
import os
import socket
import ssl
import statistics
import threading
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
config = configparser.ConfigParser()
if not config.read(os.path.join(PROJECT_ROOT, 'config.ini'), encoding='utf-8'):
    raise SystemExit(f'config.ini not found in {PROJECT_ROOT}')

HOST = config.get('client', 'server_ip')
PORT = config.getint('client', 'server_port')
CA_FILE = os.path.join(PROJECT_ROOT, config.get('client', 'ca_file'))
SERVER_NAME = config.get('client', 'server_name')

CONNECT_TRIALS = 20             # new connections for the connection setup test
LOGIN_TRIALS = 10               # logins for the login test (each one hashes the password, so it is slow on purpose)
REQUEST_TRIALS = 100            # requests for each response time test
CLIENT_COUNTS = [1, 5, 10, 20]  # simultaneous clients for the throughput test
REQUESTS_PER_CLIENT = 50        # PINGs each client sends in the throughput test

tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
tls_context.minimum_version = ssl.TLSVersion.TLSv1_2
tls_context.load_verify_locations(CA_FILE)


class Connection:
    # One TLS connection to the server. Used by one thread only.

    def __init__(self):
        # Connect in blocking mode like the real client. (A timeout set before connecting
        # makes Windows add up to ~15 ms of timer delay to the connect, which would skew the numbers.)
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)

        start = time.perf_counter()
        raw.connect((HOST, PORT))
        tcp_done = time.perf_counter()
        self.sock = tls_context.wrap_socket(raw, server_hostname=SERVER_NAME)
        tls_done = time.perf_counter()

        self.tcp_ms = (tcp_done - start) * 1000  # TCP three-way handshake
        self.tls_ms = (tls_done - tcp_done) * 1000  # TLS handshake (certificate check + key exchange)
        self.sock.settimeout(10)  # fail instead of hanging forever if the server stops answering
        self.reader = self.sock.makefile('r', encoding='utf-8')

    def request(self, message):
        # Sends one message and waits for the reply.
        # Returns (reply, response time in ms from sending the request to receiving the whole reply).
        start = time.perf_counter()
        self.sock.sendall((json.dumps(message) + '\n').encode('utf-8'))
        line = self.reader.readline()
        elapsed_ms = (time.perf_counter() - start) * 1000

        if not line:
            raise ConnectionError('The server closed the connection')
        return json.loads(line), elapsed_ms

    def close(self):
        self.reader.close()
        self.sock.close()


def print_header():
    print(f'\n{"Test":<26}{"Count":>7}{"Avg ms":>10}{"Median":>10}{"95th %":>10}{"Min":>10}{"Max":>10}')
    print('-' * 83)


def print_row(name, times):
    # One table row: average, median, 95th percentile, min and max of the measured times
    p95 = statistics.quantiles(times, n=20)[18]
    print(f'{name:<26}{len(times):>7}{statistics.mean(times):>10.2f}{statistics.median(times):>10.2f}'
          f'{p95:>10.2f}{min(times):>10.2f}{max(times):>10.2f}')


def login(connection, username, password):
    # Returns the LOGIN response time in ms. Retries for a moment if the server has not
    # finished logging out the same user from the previous connection yet.
    for _ in range(20):
        reply, elapsed_ms = connection.request({'type': 'LOGIN', 'username': username, 'password': password})
        if reply.get('type') == 'LOGIN_SUCCESS':
            return elapsed_ms
        if reply.get('code') != 'ALREADY_LOGGED_IN':
            raise SystemExit(f'Login failed: {reply.get("message")}')
        time.sleep(0.1)
    raise SystemExit(f'{username} is logged in on another client. Log it out and try again.')


def test_connection_setup():
    tcp_times, tls_times = [], []
    for _ in range(CONNECT_TRIALS):
        connection = Connection()
        tcp_times.append(connection.tcp_ms)
        tls_times.append(connection.tls_ms)
        connection.request({'type': 'PING'})  # lets the server finish its side of the handshake before we close
        connection.close()
    print_row('TCP connect', tcp_times)
    print_row('TLS handshake', tls_times)


def test_login(username, password):
    times = []
    for _ in range(LOGIN_TRIALS):
        connection = Connection()
        times.append(login(connection, username, password))
        connection.request({'type': 'LOGOUT'})
        connection.close()
    print_row('LOGIN', times)


def test_requests(username, password):
    connection = Connection()
    login(connection, username, password)

    for message in ({'type': 'PING'}, {'type': 'LIST_AUCTIONS'}):
        times = []
        for _ in range(REQUEST_TRIALS):
            reply, elapsed_ms = connection.request(message)
            if reply.get('type') not in ('PONG', 'AUCTION_LIST'):
                raise SystemExit(f'Unexpected reply to {message["type"]}: {reply}')
            times.append(elapsed_ms)
        print_row(message['type'], times)

    auction_count = len(reply['auctions'])
    connection.request({'type': 'LOGOUT'})
    connection.close()
    return auction_count


def run_clients(client_count):
    # client_count clients each send REQUESTS_PER_CLIENT PINGs as fast as possible, all at the same time.
    # Returns (requests per second, average response time in ms).
    connections = [Connection() for _ in range(client_count)]  # connect first so only the requests are timed
    start_together = threading.Barrier(client_count + 1)
    all_times, errors = [], []
    times_lock = threading.Lock()

    def client_thread(connection):
        times = []
        start_together.wait()
        try:
            for _ in range(REQUESTS_PER_CLIENT):
                times.append(connection.request({'type': 'PING'})[1])
        except (OSError, ValueError) as error:
            errors.append(error)
        with times_lock:
            all_times.extend(times)

    threads = [threading.Thread(target=client_thread, args=(c,)) for c in connections]
    for thread in threads:
        thread.start()

    start_together.wait()
    start = time.perf_counter()
    for thread in threads:
        thread.join()
    elapsed = time.perf_counter() - start

    for connection in connections:
        connection.close()
    if errors:
        raise SystemExit(f'{len(errors)} client(s) failed during the throughput test: {errors[0]}')
    return len(all_times) / elapsed, statistics.mean(all_times)


def test_throughput():
    print(f'\n{"Clients":>7}{"Requests":>10}{"Requests/s":>12}{"Avg ms":>10}')
    print('-' * 39)
    for client_count in CLIENT_COUNTS:
        per_second, average_ms = run_clients(client_count)
        print(f'{client_count:>7}{client_count * REQUESTS_PER_CLIENT:>10}{per_second:>12.0f}{average_ms:>10.2f}')


def main():
    print(f'SOLD! performance test - server {HOST}:{PORT}')
    username = input('Username: ').strip()
    password = getpass.getpass('Password: ')

    print('\n1. Response time (milliseconds)')
    print_header()
    test_connection_setup()
    test_login(username, password)
    auction_count = test_requests(username, password)
    print(f'(LIST_AUCTIONS returned {auction_count} auctions)')

    print(f'\n2. Throughput: simultaneous clients each sending {REQUESTS_PER_CLIENT} PINGs')
    test_throughput()


if __name__ == '__main__':
    try:
        main()
    except ssl.SSLCertVerificationError:
        print('Refusing to connect: the server certificate does not match certs/server.crt.')
    except OSError as error:
        print(f'Could not connect to the server at {HOST}:{PORT}: {error}')
        