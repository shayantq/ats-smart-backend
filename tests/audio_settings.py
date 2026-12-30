"""تنظیمات آزمون صوت مستقل از فایل محیطی توسعه‌دهنده."""

from app.audio_analytics.settings import AudioSettings


class IsolatedAudioSettings(AudioSettings):
    model_config = AudioSettings.model_config.copy()
    model_config["env_file"] = None
