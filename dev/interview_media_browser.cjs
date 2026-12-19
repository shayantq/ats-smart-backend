/* تماس و تصویر کاملاً مصنوعی برای آزمون محلی SFU و ضبط. */
const fs = require("fs");
const path = require("path");
const { chromium } = require("../frontend/node_modules/@playwright/test");

const directory = process.env.ATS_VIDEO_TEST_DIR;
if (!directory) throw new Error("synthetic_test_directory_required");
const cdpUrl = process.env.ATS_VIDEO_CDP_URL || "http://127.0.0.1:19222";
const origin = process.env.ATS_VIDEO_ASSETS_URL || "http://127.0.0.1:8088";
const mediaUrl = process.env.ATS_VIDEO_MEDIA_URL || "ws://127.0.0.1:7880";
for (const value of [cdpUrl, origin, mediaUrl]) {
  if (!["127.0.0.1", "localhost", "[::1]"].includes(new URL(value).hostname)) {
    throw new Error("synthetic_test_requires_loopback");
  }
}

async function join(page, token, role) {
  await page.goto(origin);
  await page.evaluate(async ({ token, role, mediaUrl }) => {
    const { Room, RoomEvent, Track } = window.LivekitClient;
    const peers = [];
    const Native = window.RTCPeerConnection;
    window.RTCPeerConnection = class extends Native {
      constructor(...args) {
        super(...args);
        peers.push(this);
      }
    };
    const room = new Room({ adaptiveStream: false, dynacast: false });
    const delays = [];
    const received = { audio: 0, video: 0 };
    room.on(RoomEvent.TrackSubscribed, track => {
      received[track.kind] += 1;
      const element = track.attach();
      element.muted = true;
      element.autoplay = true;
      document.body.appendChild(element);
      if (track.kind !== "video" || role !== "interviewer") return;
      const receiver = document.createElement("canvas");
      receiver.width = 512;
      receiver.height = 288;
      const context = receiver.getContext("2d", { willReadFrequently: true });
      const measure = () => {
        if (element.readyState >= 2) {
          context.drawImage(element, 0, 0, 512, 288);
          let timestamp = 0;
          for (let bit = 0; bit < 32; bit++) {
            const pixel = context.getImageData(bit * 16 + 8, 8, 1, 1).data;
            timestamp = ((timestamp << 1) | (pixel[0] + pixel[1] + pixel[2] > 384 ? 1 : 0)) >>> 0;
          }
          const delay = ((Date.now() >>> 0) - timestamp) >>> 0;
          if (delay < 10000) delays.push(delay);
        }
        element.requestVideoFrameCallback(measure);
      };
      element.requestVideoFrameCallback(measure);
    });
    await room.connect(mediaUrl, token);
    const canvas = document.createElement("canvas");
    canvas.width = 512;
    canvas.height = 288;
    const context = canvas.getContext("2d");
    const draw = () => {
      context.fillStyle = "#446699";
      context.fillRect(0, 0, 512, 288);
      const timestamp = Date.now() >>> 0;
      for (let bit = 0; bit < 32; bit++) {
        context.fillStyle = ((timestamp >>> (31 - bit)) & 1) ? "#ffffff" : "#000000";
        context.fillRect(bit * 16, 0, 16, 16);
      }
    };
    draw();
    const timer = setInterval(draw, 67);
    const stream = canvas.captureStream(15);
    await room.localParticipant.publishTrack(stream.getVideoTracks()[0], {
      source: Track.Source.Camera,
      simulcast: false,
      videoCodec: "vp8",
      videoEncoding: { maxBitrate: 500000, maxFramerate: 15 },
    });
    const audio = new AudioContext();
    const oscillator = audio.createOscillator();
    const destination = audio.createMediaStreamDestination();
    oscillator.connect(destination);
    oscillator.start();
    await audio.resume();
    await room.localParticipant.publishTrack(destination.stream.getAudioTracks()[0], {
      source: Track.Source.Microphone,
    });
    window.videoTest = { room, peers, delays, received, timer, audio };
  }, { token, role, mediaUrl });
}

async function main() {
  const tokens = JSON.parse(fs.readFileSync(path.join(directory, "browser-tokens.json"), "utf8"));
  const browser = await chromium.connectOverCDP(cdpUrl);
  const pages = [];
  try {
    for (const context of browser.contexts()) {
      for (const page of context.pages()) await page.close();
    }
    for (const role of ["candidate", "interviewer"]) {
      const page = await browser.newPage();
      pages.push(page);
      await join(page, tokens[role], role);
    }
    await pages[1].waitForFunction(() => window.videoTest.delays.length >= 30, { timeout: 30000 });
    const tracks = await pages[0].evaluate(() =>
      Array.from(window.videoTest.room.localParticipant.trackPublications.values()).map(track => track.trackSid),
    );
    fs.writeFileSync(path.join(directory, "browser-ready.json"), JSON.stringify({ candidate_track_ids: tracks }));
    await pages[1].evaluate(async () => {
      let connected = 0;
      for (const peer of window.videoTest.peers) {
        for (const stat of (await peer.getStats()).values()) {
          if (stat.type === "transport" && stat.dtlsState === "connected") connected += 1;
        }
      }
      window.videoTest.dtlsConnectedDuringCall = connected;
    });
    const started = Date.now();
    while (!fs.existsSync(path.join(directory, "browser-stop"))) {
      if (Date.now() - started > 90000) throw new Error("synthetic_call_time_cap");
      await new Promise(resolve => setTimeout(resolve, 250));
    }
    const result = await pages[1].evaluate(async () => {
      const test = window.videoTest;
      const values = test.delays.slice(5).sort((a, b) => a - b);
      let dtlsConnected = 0;
      for (const peer of test.peers) {
        try {
          for (const stat of (await peer.getStats()).values()) {
            if (stat.type === "transport" && stat.dtlsState === "connected") dtlsConnected += 1;
          }
        } catch { /* پایان جلسه ممکن است PeerConnection را بسته باشد. */ }
      }
      return {
        delay_samples: values.length,
        delay_median_ms: values[Math.floor(values.length * 0.5)],
        delay_p95_ms: values[Math.min(values.length - 1, Math.floor(values.length * 0.95))],
        received_audio: test.received.audio,
        received_video: test.received.video,
        dtls_connected_during_call: Math.max(dtlsConnected, test.dtlsConnectedDuringCall || 0),
      };
    });
    fs.writeFileSync(path.join(directory, "browser-result.json"), JSON.stringify(result));
    console.log(JSON.stringify(result));
  } finally {
    for (const page of pages) {
      try {
        await page.evaluate(async () => {
          const test = window.videoTest;
          if (!test) return;
          clearInterval(test.timer);
          await test.room.disconnect();
          await test.audio.close();
        });
        await page.close();
      } catch { /* قطع اجباری اتاق بخشی از آزمون است. */ }
    }
    await browser.close();
  }
}

main().catch(error => {
  console.log(JSON.stringify({ error_class: error.name }));
  process.exitCode = 1;
});
