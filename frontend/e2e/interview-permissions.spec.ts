import { expect, test } from "@playwright/test";

test("مجوز دوربین و میکروفون فقط در سند اتاق مصاحبه در دسترس است", async ({ request }) => {
  const room = "/interview-room/12345678-1234-1234-1234-123456789abc";
  for (const path of ["/", "/interview-room/invalid"]) {
    const response = await request.get(path);
    expect(response.ok()).toBe(true);
    expect(response.headers()["permissions-policy"]).toContain("camera=(), microphone=()");
  }
  for (const path of [room, `${room}/?test=1`]) {
    const response = await request.get(path);
    expect(response.ok()).toBe(true);
    expect(response.headers()["permissions-policy"]).toContain("camera=(self), microphone=(self)");
    expect(response.headers()["permissions-policy"]).toContain("geolocation=(), payment=(), usb=()");
  }
});
