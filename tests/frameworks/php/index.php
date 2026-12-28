<?php
$db = new PDO('sqlite:/tmp/shop.db');
$db->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
$db->exec('PRAGMA busy_timeout = 20000');
$db->exec('CREATE TABLE IF NOT EXISTS account (id INTEGER PRIMARY KEY, balance INTEGER)');
$db->exec('CREATE TABLE IF NOT EXISTS coupon (account INTEGER NOT NULL)');
$db->exec('CREATE TABLE IF NOT EXISTS coupon_once (account INTEGER NOT NULL UNIQUE)');

function say($status, $content) {
    http_response_code($status);
    header('Content-Type: application/json');
    echo json_encode($content, JSON_FORCE_OBJECT);
    exit;
}

function one($db, $sql, $values) {
    $query = $db->prepare($sql);
    $query->execute($values);
    return $query->fetchColumn();
}

$path = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
$name = $_SERVER['REQUEST_METHOD'] . ' ' . $path;
$id = (int) ($_REQUEST['id'] ?? 0);

if ($name === 'GET /wait') {
    if (isset($_GET['session'])) {
        session_start();
    }
    usleep(200000);
    say(200, []);
}
if ($name === 'POST /login') {
    session_start();
    say(200, []);
}
if ($name === 'POST /new') {
    $db->exec('INSERT INTO account (balance) VALUES (100)');
    say(200, ['id' => (int) $db->lastInsertId()]);
}
if ($name === 'GET /state') {
    $coupons = one($db, 'SELECT COUNT(*) FROM coupon WHERE account = ?', [$id])
        + one($db, 'SELECT COUNT(*) FROM coupon_once WHERE account = ?', [$id]);
    say(200, ['discount' => $coupons * 10]);
}
if ($name === 'POST /faulty/coupon') {
    session_start();
    if (one($db, 'SELECT COUNT(*) FROM coupon WHERE account = ?', [$id])) {
        say(409, []);
    }
    usleep(5000);
    $db->prepare('INSERT INTO coupon VALUES (?)')->execute([$id]);
    say(200, []);
}
if ($name === 'POST /repaired/coupon') {
    session_start();
    usleep(5000);
    $query = $db->prepare('INSERT INTO coupon_once VALUES (?) ON CONFLICT DO NOTHING');
    $query->execute([$id]);
    say($query->rowCount() ? 200 : 409, []);
}
say(404, []);
