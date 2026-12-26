// فقط برای آزمون محلی. هر فریم، زمان را در دوازده خانهٔ دودویی و فرکانس متناظر ثبت می‌کند.
const { chromium } = require("../frontend/node_modules/playwright");

async function main() {
  const browser = await chromium.launch({ channel: "chrome", args: [
    "--autoplay-policy=no-user-gesture-required", "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
  ] });
  try {
    const page = await browser.newPage();
    await page.goto("http://127.0.0.1:7880/");
    await page.addScriptTag({ path: require("path").resolve(__dirname, "../frontend/node_modules/livekit-client/dist/livekit-client.umd.js") });
    await page.evaluate(async ({token, mode}) => {
      const { Room, Track } = window.LivekitClient;
      const room = new Room({ adaptiveStream: false, dynacast: false });
      await room.connect("ws://127.0.0.1:7880", token);
      const canvas = document.createElement("canvas");
      canvas.width = 640;
      canvas.height = 360;
      document.body.appendChild(canvas);
      const ctx = canvas.getContext("2d");
      const ac = new AudioContext();
      await ac.resume();
      const osc = ac.createOscillator(), gain = ac.createGain(), out = ac.createMediaStreamDestination();
      osc.connect(gain);
      gain.connect(out);
      osc.start();
      function draw() {
        const t = ac.currentTime, n = Math.floor(t * 10);
        osc.frequency.value = 400 + 40 * (n % 80);
        gain.gain.value = t % 1 < 0.76 ? (Math.floor(t / 3) % 2 ? 0.25 : 0.05) : 0.002;
        ctx.fillStyle = "#113344";
        ctx.fillRect(0, 0, 640, 360);
        for (let i = 0; i < 12; i++) {
          ctx.fillStyle = n & (1 << i) ? "white" : "black";
          ctx.fillRect(20 + i * 50, 20, 45, 65);
        }
        ctx.fillStyle = "white";
        ctx.font = "68px Arial";
        ctx.fillText((n / 10).toFixed(1) + " s", 100, 200);
        ctx.font = "30px Arial";
        ctx.fillText(osc.frequency.value + " Hz", 100, 280);
      }
      draw();
      setInterval(draw, 20);
      async function publishCamera() {
        const camera = canvas.captureStream(24).getVideoTracks()[0];
        await room.localParticipant.publishTrack(camera, { source: Track.Source.Camera, simulcast: false });
        return camera;
      }
      if (mode !== "video") await room.localParticipant.publishTrack(out.stream.getAudioTracks()[0],
        { source: Track.Source.Microphone, dtx: false, red: false });
      await new Promise(resolve => setTimeout(resolve, 700));
      let camera = mode === "audio" ? null : await publishCamera();
      window.switchCamera = async () => {
        await room.localParticipant.unpublishTrack(camera);
        await new Promise(resolve => setTimeout(resolve, 1200));
        camera = await publishCamera();
      };
      window.leave = () => room.disconnect();
    }, {token: process.env.ATS_SYNTHETIC_TOKEN, mode: process.env.ATS_SYNTHETIC_MODE});
    console.log("ready");
    for await (const data of process.stdin) {
      if (String(data).trim() !== "switch") break;
      await page.evaluate(() => window.switchCamera());
      console.log("switched");
    }
    await page.evaluate(() => window.leave());
  } finally {
    await browser.close();
  }
}
main().catch(() => { process.exitCode = 1; });
