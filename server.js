'use strict';

const http = require('node:http');

const HOST = process.env.HOST || '127.0.0.1';
const PORT = Number(process.env.PORT || 3000);

/**
 * Request handler for the bookmark service.
 * Scaffold stage: only the health endpoint is wired up.
 * Later tasks (T-04) mount the bookmark API and the HTML page here.
 */
function handleRequest(req, res) {
  const url = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`);

  if (url.pathname === '/health') {
    res.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('ok');
    return;
  }

  res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
  res.end('Not Found');
}

function createServer() {
  return http.createServer(handleRequest);
}

function start() {
  const server = createServer();
  server.listen(PORT, HOST, () => {
    console.log(`Bookmark server listening on http://${HOST}:${PORT}`);
  });
  return server;
}

if (require.main === module) {
  start();
}

module.exports = { createServer, handleRequest, HOST, PORT };
