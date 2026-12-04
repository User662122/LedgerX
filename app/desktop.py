"""Desktop launcher: choose an Accurate database, then show the original UI."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from app.db import Store
from app.discovery import scan_root, detect_default_root
from app.reader import calculate
from app.ledger import read_ledger

HTML = Path(__file__).resolve().parent / 'static' / 'ledgerlive.html'


def choose_database(store):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    root = tk.Tk()
    root.title('LedgerX — Select database')
    root.geometry('900x540')
    folder = tk.StringVar(value=store.get_setting('db_root') or detect_default_root())
    selected = [None]
    tk.Label(root, text='Choose the folder containing your company databases, then select an MDB file.').pack(anchor='w', padx=12, pady=8)
    bar = tk.Frame(root); bar.pack(fill='x', padx=12)
    tk.Entry(bar, textvariable=folder).pack(side='left', fill='x', expand=True)
    def browse():
        path = filedialog.askdirectory(parent=root, initialdir=folder.get() or None)
        if path:
            folder.set(path)
    tk.Button(bar, text='Browse…', command=browse).pack(side='left', padx=5)
    table = ttk.Treeview(root, columns=('company', 'year', 'file', 'path'), show='headings')
    for col, width in [('company',240),('year',70),('file',180),('path',360)]:
        table.heading(col, text=col.capitalize()); table.column(col, width=width)
    table.pack(fill='both', expand=True, padx=12, pady=8)
    status = tk.StringVar(value='Choose a folder and click Scan.')
    tk.Label(root, textvariable=status, anchor='w').pack(fill='x', padx=12)
    def scan():
        result = scan_root(folder.get())
        for item in table.get_children(): table.delete(item)
        for entry in result['entries']:
            table.insert('', 'end', values=(entry['company'], entry['year'], entry['name'], entry['path']))
        store.set_setting('db_root', folder.get())
        status.set(f"Found {len(result['entries'])} files. " + ('Some folders could not be read; see warning.' if result['errors'] else ''))
        if result['errors']:
            messagebox.showwarning('Scan warnings', '\n'.join(result['errors'][:20]), parent=root)
    def select():
        selection = table.selection()
        if not selection:
            messagebox.showinfo('Select database', 'Select an MDB file first.', parent=root); return
        selected[0] = table.item(selection[0], 'values')[3]
        store.set_setting('active_db_path', selected[0])
        root.destroy()
    buttons = tk.Frame(root); buttons.pack(pady=10)
    tk.Button(buttons, text='Scan', command=scan).pack(side='left', padx=5)
    tk.Button(buttons, text='Open selected database', command=select).pack(side='left', padx=5)
    table.bind('<Double-1>', lambda event: select())
    if folder.get(): root.after(100, scan)
    root.mainloop()
    return selected[0]


def make_server(store, path):
    lock = threading.Lock()
    state = {'key': None}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def send(self, status, data, content_type='application/json; charset=utf-8'):
            if not isinstance(data, bytes): data = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status); self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data))); self.send_header('Cache-Control', 'no-store')
            self.end_headers(); self.wfile.write(data)
        def allowed(self):
            return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'
        def do_GET(self):
            if not self.allowed(): return self.send(403, {'error': 'Invalid host'})
            route = urlsplit(self.path).path
            if route == '/': return self.send(200, HTML.read_bytes(), 'text/html; charset=utf-8')
            if route == '/api/aliases': return self.send(200, {'aliases': store.get_aliases()})
            if route == '/api/ledger':
                code = parse_qs(urlsplit(self.path).query).get('code', [''])[0]
                try:
                    if not code or len(code) > 100: raise ValueError('Invalid ledger code')
                    return self.send(200, read_ledger(path, code))
                except Exception as exc:
                    return self.send(500, {'error': str(exc)})
            if route == '/api/data':
                try:
                    with lock:
                        st = Path(path).stat(); key = (st.st_size, st.st_mtime_ns)
                        if key != state['key']:
                            rows, totals, company = calculate(path)
                            store.save_trial_balance(rows, totals, company, path)
                            state['key'] = key
                        tb = store.load_trial_balance()
                    return self.send(200, {'company': tb['company'], 'trial_balance': {'rows': tb['rows'], 'totals': tb['totals']}})
                except Exception as exc:
                    return self.send(500, {'error': str(exc)})
            return self.send(404, {'error': 'Not found'})
        def do_POST(self):
            origin = self.headers.get('Origin')
            if not self.allowed() or origin != f'http://127.0.0.1:{self.server.server_port}':
                return self.send(403, {'error': 'Invalid origin'})
            if urlsplit(self.path).path != '/api/aliases': return self.send(404, {'error': 'Not found'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 2000000: raise ValueError('Invalid length')
                data = json.loads(self.rfile.read(length))
                aliases = data.get('aliases')
                if not isinstance(aliases, dict) or len(aliases) > 5000: raise ValueError('Invalid aliases')
                store.save_aliases(aliases)
                return self.send(200, {'ok': True})
            except (ValueError, TypeError, AttributeError): return self.send(400, {'error': 'Invalid request'})
    return ThreadingHTTPServer(('127.0.0.1', 0), Handler)


def main():
    import webview
    store = Store()
    path = choose_database(store)
    if not path:
        store.close(); return
    server = make_server(store, path)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    webview.create_window('LedgerX', f'http://127.0.0.1:{server.server_port}/', width=1280, height=800)
    try: webview.start()
    finally:
        server.shutdown(); server.server_close(); thread.join(); store.close()
