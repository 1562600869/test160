#!/usr/bin/env python3
import json
import sqlite3
import threading
from datetime import datetime
from http.server import HTTPServer, SimpleHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

DB_PATH = 'bank.db'
event_handlers = []
read_model_events = {}
read_model_lock = threading.Lock()


def init_db():
    conn = get_connection()
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS events
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  type TEXT NOT NULL,
                  data TEXT NOT NULL,
                  timestamp TEXT NOT NULL,
                  version INTEGER NOT NULL,
                  aggregate_id TEXT NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS accounts_view
                 (account_id TEXT PRIMARY KEY,
                  balance REAL NOT NULL DEFAULT 0,
                  version INTEGER NOT NULL DEFAULT 0,
                  last_updated TEXT NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS snapshots
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  aggregate_id TEXT NOT NULL,
                  version INTEGER NOT NULL,
                  balance REAL NOT NULL,
                  state TEXT NOT NULL,
                  timestamp TEXT NOT NULL)''')
    c.execute('''CREATE UNIQUE INDEX IF NOT EXISTS idx_snapshots_agg_version 
                 ON snapshots(aggregate_id, version)''')
    conn.commit()
    conn.close()


def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


def subscribe_to_events(handler):
    event_handlers.append(handler)


def notify_handlers(event):
    for handler in event_handlers:
        handler(event)
    aggregate_id = event['aggregate_id']
    with read_model_lock:
        if aggregate_id in read_model_events:
            for evt in read_model_events[aggregate_id]:
                evt.set()
            del read_model_events[aggregate_id]


def wait_for_read_model(aggregate_id, timeout=5.0):
    event = threading.Event()
    with read_model_lock:
        if aggregate_id not in read_model_events:
            read_model_events[aggregate_id] = []
        read_model_events[aggregate_id].append(event)
    return event.wait(timeout)


def save_snapshot(aggregate_id, version, balance, state):
    conn = get_connection()
    c = conn.cursor()
    try:
        c.execute('''INSERT OR REPLACE INTO snapshots 
                     (aggregate_id, version, balance, state, timestamp)
                     VALUES (?, ?, ?, ?, ?)''',
                  (aggregate_id, version, balance, json.dumps(state), datetime.now().isoformat()))
        conn.commit()
    finally:
        conn.close()


def get_latest_snapshot(aggregate_id):
    conn = get_connection()
    c = conn.cursor()
    c.execute('''SELECT version, balance, state FROM snapshots 
                 WHERE aggregate_id = ? ORDER BY version DESC LIMIT 1''', (aggregate_id,))
    row = c.fetchone()
    conn.close()
    if row:
        return {
            'version': row[0],
            'balance': row[1],
            'state': json.loads(row[2])
        }
    return None


def replay_events(aggregate_id, up_to_version=None):
    snapshot = get_latest_snapshot(aggregate_id)
    conn = get_connection()
    c = conn.cursor()
    
    start_version = 0
    state = {'balance': 0, 'version': 0, 'exists': False}
    
    if snapshot:
        start_version = snapshot['version']
        state['balance'] = snapshot['balance']
        state['version'] = snapshot['version']
        state['exists'] = snapshot['state'].get('exists', start_version > 0)
    
    query = '''SELECT type, data, version FROM events 
               WHERE aggregate_id = ? AND version > ? ORDER BY id ASC'''
    params = [aggregate_id, start_version]
    
    if up_to_version is not None:
        query += ' AND version <= ?'
        params.append(up_to_version)
    
    c.execute(query, params)
    rows = c.fetchall()
    conn.close()
    
    for row in rows:
        event_type, data, version = row
        data = json.loads(data)
        apply_event(state, event_type, data)
        state['version'] = version
    
    return state


def apply_event(state, event_type, data):
    if event_type == 'AccountCreated':
        state['exists'] = True
    elif event_type == 'MoneyDeposited':
        state['balance'] += data['amount']
    elif event_type == 'MoneyWithdrawn':
        state['balance'] -= data['amount']
    elif event_type == 'MoneyTransferred':
        if data['direction'] == 'in':
            state['balance'] += data['amount']
        else:
            state['balance'] -= data['amount']


def append_event(event_type, aggregate_id, data, expected_version):
    conn = get_connection()
    conn.isolation_level = None
    c = conn.cursor()
    
    try:
        c.execute('BEGIN EXCLUSIVE')
        
        c.execute('''SELECT MAX(version) FROM events WHERE aggregate_id = ?''', (aggregate_id,))
        current_version = c.fetchone()[0] or 0
        
        if expected_version != current_version:
            c.execute('ROLLBACK')
            conn.close()
            return False, 'Version conflict', 409
        
        new_version = current_version + 1
        timestamp = datetime.now().isoformat()
        
        c.execute('''INSERT INTO events (type, data, timestamp, version, aggregate_id)
                     VALUES (?, ?, ?, ?, ?)''',
                  (event_type, json.dumps(data), timestamp, new_version, aggregate_id))
        event_id = c.lastrowid
        
        c.execute('COMMIT')
        
        event = {
            'id': event_id,
            'type': event_type,
            'aggregate_id': aggregate_id,
            'data': data,
            'timestamp': timestamp,
            'version': new_version
        }
        
        if new_version % 10 == 0:
            final_state = replay_events(aggregate_id)
            save_snapshot(aggregate_id, new_version, final_state['balance'], 
                         {'exists': final_state['exists']})
        
        notify_handlers(event)
        
        return True, event, 200
    except Exception as e:
        try:
            c.execute('ROLLBACK')
        except:
            pass
        conn.close()
        raise e
    finally:
        if conn:
            conn.close()


def update_read_model(event):
    conn = get_connection()
    c = conn.cursor()
    try:
        account_id = event['aggregate_id']
        data = event['data']
        
        c.execute("SELECT balance, version FROM accounts_view WHERE account_id = ?", (account_id,))
        row = c.fetchone()
        
        if row:
            balance, version = row
        else:
            balance, version = 0, 0
        
        state = {'balance': balance}
        apply_event(state, event['type'], data)
        
        timestamp = datetime.now().isoformat()
        c.execute('''INSERT OR REPLACE INTO accounts_view 
                     (account_id, balance, version, last_updated)
                     VALUES (?, ?, ?, ?)''',
                  (account_id, state['balance'], event['version'], timestamp))
        
        if event['type'] == 'MoneyTransferred' and data['direction'] == 'out':
            target_id = data['target_account_id']
            c.execute("SELECT balance, version FROM accounts_view WHERE account_id = ?", (target_id,))
            target_row = c.fetchone()
            if target_row:
                target_balance, _ = target_row
                c.execute('''UPDATE accounts_view 
                             SET balance = ?, last_updated = ?
                             WHERE account_id = ?''',
                          (target_balance + data['amount'], timestamp, target_id))
        
        conn.commit()
    finally:
        conn.close()


subscribe_to_events(update_read_model)


def get_account_history(aggregate_id):
    conn = get_connection()
    c = conn.cursor()
    c.execute("SELECT type, data, timestamp, version FROM events WHERE aggregate_id = ? ORDER BY id ASC", (aggregate_id,))
    rows = c.fetchall()
    conn.close()
    history = []
    for row in rows:
        history.append({
            'type': row[0],
            'data': json.loads(row[1]),
            'timestamp': row[2],
            'version': row[3]
        })
    return history


def get_all_accounts():
    conn = get_connection()
    c = conn.cursor()
    c.execute("SELECT account_id, balance, version FROM accounts_view ORDER BY account_id")
    rows = c.fetchall()
    conn.close()
    accounts = []
    for row in rows:
        accounts.append({
            'account_id': row[0],
            'balance': row[1],
            'version': row[2]
        })
    return accounts


class RequestHandler(SimpleHTTPRequestHandler):
    def _set_headers(self, status_code=200, content_type='application/json'):
        self.send_response(status_code)
        self.send_header('Content-type', content_type)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()

    def do_OPTIONS(self):
        self._set_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        
        if path == '/' or path == '':
            self.path = '/index.html'
            return super().do_GET()
        elif path == '/api/accounts':
            accounts = get_all_accounts()
            self._set_headers()
            self.wfile.write(json.dumps(accounts).encode())
        elif path.startswith('/api/accounts/'):
            parts = path.split('/')
            if len(parts) >= 4:
                account_id = parts[3]
                if parts[-1] == 'history':
                    history = get_account_history(account_id)
                    self._set_headers()
                    self.wfile.write(json.dumps(history).encode())
                elif parts[-1] == 'snapshot':
                    query = parse_qs(parsed.query)
                    version = int(query.get('version', [0])[0])
                    state = replay_events(account_id, version)
                    self._set_headers()
                    self.wfile.write(json.dumps({
                        'balance': state['balance'],
                        'version': state['version'],
                        'exists': state['exists']
                    }).encode())
                else:
                    state = replay_events(account_id)
                    self._set_headers()
                    self.wfile.write(json.dumps({
                        'account_id': account_id,
                        'balance': state['balance'],
                        'version': state['version'],
                        'exists': state['exists']
                    }).encode())
        else:
            return super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        strong_consistency = query.get('consistency', [''])[0] == 'strong'
        
        content_length = int(self.headers['Content-Length'])
        post_data = self.rfile.read(content_length)
        data = json.loads(post_data.decode())
        
        if path == '/api/commands/create-account':
            account_id = data['account_id']
            state = replay_events(account_id)
            if state['exists']:
                self._set_headers(400)
                self.wfile.write(json.dumps({'error': 'Account already exists'}).encode())
                return
            
            success, result, code = append_event(
                'AccountCreated', account_id,
                {'initial_balance': data.get('initial_balance', 0)},
                expected_version=0
            )
            
            if success and data.get('initial_balance', 0) > 0:
                success2, result2, code2 = append_event(
                    'MoneyDeposited', account_id,
                    {'amount': data['initial_balance']},
                    expected_version=1
                )
                if success2:
                    result = result2
                    code = code2
            
            if success and strong_consistency:
                wait_for_read_model(account_id)
            
            self._set_headers(code if not success else 201)
            self.wfile.write(json.dumps(result if success else {'error': result}).encode())
            
        elif path == '/api/commands/deposit':
            account_id = data['account_id']
            amount = data['amount']
            expected_version = data['expected_version']
            
            if amount <= 0:
                self._set_headers(400)
                self.wfile.write(json.dumps({'error': 'Amount must be positive'}).encode())
                return
            
            state = replay_events(account_id)
            if not state['exists']:
                self._set_headers(404)
                self.wfile.write(json.dumps({'error': 'Account not found'}).encode())
                return
            
            success, result, code = append_event(
                'MoneyDeposited', account_id,
                {'amount': amount},
                expected_version
            )
            
            if success and strong_consistency:
                wait_for_read_model(account_id)
            
            self._set_headers(code)
            self.wfile.write(json.dumps(result if success else {'error': result}).encode())
            
        elif path == '/api/commands/withdraw':
            account_id = data['account_id']
            amount = data['amount']
            expected_version = data['expected_version']
            
            if amount <= 0:
                self._set_headers(400)
                self.wfile.write(json.dumps({'error': 'Amount must be positive'}).encode())
                return
            
            state = replay_events(account_id)
            if not state['exists']:
                self._set_headers(404)
                self.wfile.write(json.dumps({'error': 'Account not found'}).encode())
                return
            if state['balance'] < amount:
                self._set_headers(400)
                self.wfile.write(json.dumps({'error': 'Insufficient balance'}).encode())
                return
            
            success, result, code = append_event(
                'MoneyWithdrawn', account_id,
                {'amount': amount},
                expected_version
            )
            
            if success and strong_consistency:
                wait_for_read_model(account_id)
            
            self._set_headers(code)
            self.wfile.write(json.dumps(result if success else {'error': result}).encode())
            
        elif path == '/api/commands/transfer':
            from_account = data['from_account_id']
            to_account = data['to_account_id']
            amount = data['amount']
            from_version = data['from_expected_version']
            
            if amount <= 0:
                self._set_headers(400)
                self.wfile.write(json.dumps({'error': 'Amount must be positive'}).encode())
                return
            
            from_state = replay_events(from_account)
            to_state = replay_events(to_account)
            
            if not from_state['exists'] or not to_state['exists']:
                self._set_headers(404)
                self.wfile.write(json.dumps({'error': 'Account not found'}).encode())
                return
            if from_state['balance'] < amount:
                self._set_headers(400)
                self.wfile.write(json.dumps({'error': 'Insufficient balance'}).encode())
                return
            
            success, result, code = append_event(
                'MoneyTransferred', from_account,
                {
                    'amount': amount,
                    'target_account_id': to_account,
                    'direction': 'out'
                },
                from_version
            )
            
            if success:
                append_event(
                    'MoneyTransferred', to_account,
                    {
                        'amount': amount,
                        'source_account_id': from_account,
                        'direction': 'in'
                    },
                    to_state['version']
                )
                
                if strong_consistency:
                    wait_for_read_model(from_account)
                    wait_for_read_model(to_account)
            
            self._set_headers(code)
            self.wfile.write(json.dumps(result if success else {'error': result}).encode())

    def log_message(self, format, *args):
        pass


def run_server(port=8080):
    init_db()
    server_address = ('', port)
    httpd = HTTPServer(server_address, RequestHandler)
    print(f'Server running at http://localhost:{port}')
    print('Event Sourcing & CQRS Bank Account Demo System (Enhanced)')
    print(f'  - Atomic transactions with row-level locking')
    print(f'  - Strong consistency option: add ?consistency=strong to command requests')
    print(f'  - Automatic snapshots every 10 events for fast replay')
    httpd.serve_forever()


if __name__ == '__main__':
    run_server()
