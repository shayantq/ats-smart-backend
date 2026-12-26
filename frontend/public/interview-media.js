// فقط درخواست محلی ویدیو را به همان صفحهٔ مجاز برمی‌گردانیم. هیچ توکن یا رسانه‌ای ذخیره نمی‌شود.
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));

self.addEventListener("fetch", event => {
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin || !/^\/__interview_media__\/[a-f0-9-]{36}$/.test(url.pathname)) return;
  event.respondWith(read(event));
});

async function read(event) {
  const client = event.clientId && await self.clients.get(event.clientId);
  if (!client || event.request.method !== "GET") return Response.error();
  const channel = new MessageChannel();
  const port = channel.port1;
  const signal = event.request.signal;
  return new Promise(resolve => {
    const timeout = setTimeout(cancel, 30000);
    function done(response) {
      clearTimeout(timeout);
      signal.removeEventListener("abort", cancel);
      port.close();
      resolve(response);
    }
    function cancel() {
      port.postMessage("cancel");
      done(Response.error());
    }
    if (signal.aborted) return cancel();
    signal.addEventListener("abort", cancel, { once: true });
    port.onmessage = ({ data }) => {
      if (!data?.bytes) return done(Response.error());
      done(new Response(data.bytes, {
        status: 206,
        headers: {
          "Content-Type": data.type, "Cache-Control": "private, no-store", "Accept-Ranges": "bytes",
          "Content-Length": String(data.bytes.byteLength),
          "Content-Range": "bytes " + data.start + "-" + (data.start + data.bytes.byteLength - 1) + "/" + data.size,
        },
      }));
    };
    client.postMessage({ media: event.request.url, range: event.request.headers.get("Range") }, [channel.port2]);
  });
}
