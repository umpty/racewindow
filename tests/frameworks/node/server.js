const http = require('node:http');
const { DatabaseSync } = require('node:sqlite');

const db = new DatabaseSync('/tmp/shop.db');
db.exec('PRAGMA journal_mode = WAL; PRAGMA busy_timeout = 20000');
db.exec('CREATE TABLE IF NOT EXISTS account (id INTEGER PRIMARY KEY, balance INTEGER)');
db.exec('CREATE TABLE IF NOT EXISTS coupon (account INTEGER NOT NULL)');
db.exec('CREATE TABLE IF NOT EXISTS coupon_once (account INTEGER NOT NULL UNIQUE)');

const pause = (ms) => new Promise((done) => setTimeout(done, ms));
const count = (table, id) => db.prepare(`SELECT COUNT(*) AS n FROM ${table} WHERE account = ?`).get(id).n;

async function route(name, id) {
  if (name === 'GET /wait') { await pause(200); return [200, {}]; }
  if (name === 'POST /new') {
    const made = db.prepare('INSERT INTO account (balance) VALUES (100)').run();
    return [200, { id: Number(made.lastInsertRowid) }];
  }
  if (name === 'GET /state') return [200, { discount: (count('coupon', id) + count('coupon_once', id)) * 10 }];
  if (name === 'POST /faulty/coupon') {
    if (count('coupon', id)) return [409, {}];
    await pause(5);
    db.prepare('INSERT INTO coupon VALUES (?)').run(id);
    return [200, {}];
  }
  if (name === 'POST /repaired/coupon') {
    await pause(5);
    const made = db.prepare('INSERT INTO coupon_once VALUES (?) ON CONFLICT DO NOTHING').run(id);
    return [made.changes ? 200 : 409, {}];
  }
  return [404, {}];
}

http.createServer(async (request, response) => {
  const chunks = [];
  for await (const chunk of request) chunks.push(chunk);
  const address = new URL(request.url, 'http://x');
  const form = new URLSearchParams(Buffer.concat(chunks).toString());
  const id = Number(address.searchParams.get('id') ?? form.get('id') ?? 0);
  const [status, body] = await route(`${request.method} ${address.pathname}`, id);
  response.writeHead(status, { 'Content-Type': 'application/json' });
  response.end(JSON.stringify(body));
}).listen(8000, '0.0.0.0');
