"""基于 WebSocket 流式传输的低延迟语音助手

一个生产可用的对话式语音助手，演示实时语音转文本、Claude 集成
以及低延迟文本转语音。

用法：
    1. 设置环境变量：
       - 将 .env.example 复制为 .env
       - 在 .env 中添加您的 API 密钥：
         * 获取 ElevenLabs API 密钥：https://elevenlabs.io/app/developers/api-keys
         * 获取 Anthropic API 密钥：https://console.anthropic.com/settings/keys

    2. 安装依赖：
       pip install -r requirements.txt

    3. 运行脚本：
       python stream_voice_assistant_websocket.py

    4. 交互流程：
       - 按 Enter 键开始录音
       - 对着麦克风说话
       - 按 Enter 键停止录音
       - Claude 会用合成语音回复
       - 重复上述过程，或按 Ctrl+C 退出

关键优化：
- Claude 输出的文本块一到，就立即发送给 TTS
- 无需句子缓冲 —— 音频生成立即开始
- 使用与免费套餐兼容的 MP3 音频格式
- 连续音频流配合预缓冲，防止爆音
"""

import base64
import io
import json
import os
import threading
import time

import anthropic
import elevenlabs
import numpy as np
import sounddevice as sd
import websocket
from dotenv import load_dotenv
from pydub import AudioSegment
from scipy.io import wavfile

# 从 .env 文件加载环境变量
load_dotenv()

ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")

assert ELEVENLABS_API_KEY is not None, (
    "错误：未找到 ELEVENLABS_API_KEY。请将 .env.example 复制为 .env 并添加您的 API 密钥。"
)
assert ANTHROPIC_API_KEY is not None, (
    "错误：未找到 ANTHROPIC_API_KEY。请将 .env.example 复制为 .env 并添加您的 API 密钥。"
)

SAMPLE_RATE = 44100  # 录音的音频采样率
CHANNELS = 1  # 单声道音频

elevenlabs_client = elevenlabs.ElevenLabs(
    api_key=ELEVENLABS_API_KEY, base_url="https://api.elevenlabs.io"
)

anthropic_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

# 获取可用语音并选择第一个
voices = elevenlabs_client.voices.search().voices
selected_voice = voices[0]
VOICE_ID = selected_voice.voice_id
print(f"使用语音：{selected_voice.name}（ID：{VOICE_ID}）")

# TTS 配置
TTS_MODEL_ID = "eleven_turbo_v2_5"  # 快速、低延迟的模型
TTS_OUTPUT_FORMAT = "mp3_44100_128"  # MP3 格式（兼容免费套餐）


class AudioQueue:
    """以尽可能低的延迟管理连续音频播放。

    使用 sounddevice 的 OutputStream 与基于回调的流式机制：
    - 维护一个字节缓冲区，存放传入的音频块
    - 流回调实时从缓冲区读取数据
    - 预缓冲可避免缓冲区欠载导致的爆音
    """

    # 音频缓冲区配置常量
    PRE_BUFFER_SIZE = (
        8192  # 开始播放前的最小缓冲区大小（防止起始阶段的爆音）
    )
    BUFFER_CLEANUP_THRESHOLD = 100000  # 清理缓冲区前的字节数，防止内存持续增长
    REMAINING_BYTES_THRESHOLD = 1000  # 视为播放基本结束的剩余字节数

    def __init__(self):
        self.buffer = bytearray()
        self.buffer_lock = threading.Lock()
        self.playing = False
        self.stream = None
        self.first_audio_played = False
        self.first_audio_time = None
        self.sample_rate = 44100
        self.channels = 2
        self.finished = False
        self.read_position = 0

    def add(self, audio_data):
        """将 MP3 音频块加入播放缓冲区。

        参数：
            audio_data: 原始 MP3 音频字节
        """
        try:
            # 将 MP3 解码为 PCM
            audio_segment = AudioSegment.from_mp3(io.BytesIO(audio_data))

            # 转换为 numpy 数组
            samples = np.array(audio_segment.get_array_of_samples(), dtype=np.int16)
            samples = samples.astype(np.float32) / 32768.0

            if not self.playing:
                self.sample_rate = audio_segment.frame_rate
                self.channels = audio_segment.channels

            # 根据声道数重塑形状
            if self.channels > 1:
                samples = samples.reshape((-1, self.channels))
            else:
                samples = samples.reshape((-1, 1))

            with self.buffer_lock:
                self.buffer.extend(samples.tobytes())

            # 预缓冲完成后开始播放
            if not self.playing and len(self.buffer) >= self.PRE_BUFFER_SIZE:
                self.start_playback()
        except Exception:  # noqa: S110
            # 静默跳过无法解码的无效 MP3 块
            # 这在实时流式传输 MP3 数据时很常见，因为块可能包含
            # 不完整的帧。跳过这些块可以避免控制台报错，但可能导致
            # 短暂的爆音。要彻底消除爆音，可升级到付费的 ElevenLabs 套餐
            # 并使用 pcm_44100 格式而非 MP3。
            pass

    def start_playback(self):
        """启动音频输出流。"""
        self.playing = True

        def callback(outdata, frames, _time_info, _status):
            """由 sounddevice 调用，用于填充输出缓冲区。"""
            if not self.first_audio_played:
                self.first_audio_time = time.time()
                self.first_audio_played = True

            bytes_needed = frames * self.channels * 4

            with self.buffer_lock:
                bytes_available = len(self.buffer) - self.read_position
                bytes_to_read = min(bytes_needed, bytes_available)

                if bytes_to_read > 0:
                    data = bytes(
                        self.buffer[self.read_position : self.read_position + bytes_to_read]
                    )
                    self.read_position += bytes_to_read

                    if self.read_position > self.BUFFER_CLEANUP_THRESHOLD:
                        self.buffer = self.buffer[self.read_position :]
                        self.read_position = 0
                else:
                    data = b""

            if len(data) > 0:
                audio_array = np.frombuffer(data, dtype=np.float32)
                audio_array = audio_array.reshape((-1, self.channels))

                samples_to_write = min(len(audio_array), frames)
                if samples_to_write > 0:
                    outdata[:samples_to_write] = audio_array[:samples_to_write]
                if samples_to_write < frames:
                    outdata[samples_to_write:] = 0
            else:
                outdata[:] = 0

        self.stream = sd.OutputStream(
            samplerate=self.sample_rate,
            channels=self.channels,
            callback=callback,
            dtype=np.float32,
            blocksize=2048,
        )
        self.stream.start()

    def wait_until_done(self):
        """阻塞等待，直到所有已缓冲的音频播放完毕。"""
        while True:
            with self.buffer_lock:
                remaining = len(self.buffer) - self.read_position
            if remaining < self.REMAINING_BYTES_THRESHOLD:
                break
            time.sleep(0.1)

        time.sleep(0.5)

        if self.stream:
            self.stream.stop()
            self.stream.close()
        self.playing = False


def record_audio():
    """从麦克风录音，按 Enter 键开始和停止。

    返回：
        io.BytesIO: WAV 格式的音频缓冲区
    """
    input("按 Enter 键开始录音...")
    print("录音中... 按 Enter 键停止。")
    recording = []

    def callback(indata, _frames, _time_info, _status):
        """将音频块追加到录音列表的回调。"""
        recording.append(indata.copy())

    # 创建音频输入流
    stream = sd.InputStream(
        samplerate=SAMPLE_RATE, channels=CHANNELS, callback=callback, dtype=np.float32
    )

    stream.start()
    input()  # 等待 Enter 键按下
    stream.stop()
    stream.close()

    # 将所有音频块拼接为单个数组
    audio_data = np.concatenate(recording, axis=0)

    # 将 float32 音频转换为 int16 WAV 格式
    audio_buffer = io.BytesIO()
    audio_int16 = (audio_data * 32767).astype(np.int16)
    wavfile.write(audio_buffer, SAMPLE_RATE, audio_int16)
    audio_buffer.seek(0)

    return audio_buffer


def transcribe_audio(audio_buffer):
    """使用 ElevenLabs 语音转文本转录音频。

    参数：
        audio_buffer: WAV 格式的音频数据

    返回：
        str: 转录得到的文本
    """
    print("\n正在转录...")

    # 使用 ElevenLabs Scribe 模型进行语音转文本
    transcription = elevenlabs_client.speech_to_text.convert(
        file=audio_buffer, model_id="scribe_v1"
    )

    print(f"转录结果：{transcription.text}")

    return transcription.text


def stream_claude_and_synthesize_ws(messages, audio_queue):
    """将 Claude 的回复直接流式发送到 ElevenLabs WebSocket。

    文本块不做缓冲，立即发送给 TTS，
    从而实现从首个 token 到首个音频的最小延迟。

    参数：
        messages: 对话历史（消息字典列表）
        audio_queue: AudioQueue 实例

    返回：
        str: 助手的完整回复文本
    """
    print("\n正在流式接收 Claude 的回复...\n")

    ws_url = f"wss://api.elevenlabs.io/v1/text-to-speech/{VOICE_ID}/stream-input?model_id={TTS_MODEL_ID}&output_format={TTS_OUTPUT_FORMAT}"

    ws_connected = False
    ws_finished = False

    def on_message(ws, message):
        """处理传入的 WebSocket 消息。"""
        nonlocal ws_finished
        data = json.loads(message)

        if "audio" in data and data["audio"]:
            audio_bytes = base64.b64decode(data["audio"])
            audio_queue.add(audio_bytes)

        # 检查生成是否完成
        if data.get("isFinal"):
            ws_finished = True

    def on_error(ws, error):
        print(f"\nWebSocket 错误：{error}")

    def on_close(ws, close_status_code, close_msg):
        """处理 WebSocket 连接关闭。"""
        if close_status_code or close_msg:
            print(f"\nWebSocket 已关闭，状态码 {close_status_code}：{close_msg}")

    def on_open(ws):
        nonlocal ws_connected
        ws_connected = True

        initial_message = {
            "text": " ",
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.8},
            "xi_api_key": ELEVENLABS_API_KEY,
        }
        ws.send(json.dumps(initial_message))

    ws = websocket.WebSocketApp(
        ws_url, on_message=on_message, on_error=on_error, on_close=on_close, on_open=on_open
    )

    ws_thread = threading.Thread(target=ws.run_forever)
    ws_thread.daemon = True
    ws_thread.start()

    while not ws_connected:
        time.sleep(0.01)

    response_text = ""

    # 流式接收 Claude 的回复，并将每个文本块发送到 WebSocket
    with anthropic_client.messages.stream(
        model="claude-haiku-5-5",
        max_tokens=1000,
        output_config={"effort": "low"},
        system="""你是一个有帮助的语音助手。你的回复会被 ElevenLabs 转换为语音。
不要使用 markdown 书写，因为它无法被正确地朗读出来。""",
        messages=messages,
    ) as stream:
        for text in stream.text_stream:
            print(text, end="", flush=True)
            response_text += text
            ws.send(json.dumps({"text": text, "try_trigger_generation": True}))

    ws.send(json.dumps({"text": ""}))

    # 等待 WebSocket 发出完成信号
    while not ws_finished:
        time.sleep(0.1)

    ws.close()
    ws_thread.join(timeout=2)
    print()

    return response_text


def main():
    """主执行循环。"""
    print("=== 低延迟语音助手（WebSocket）===\n")
    print("按 Ctrl+C 退出\n")

    conversation_history = []

    try:
        while True:
            audio_buffer = record_audio()
            enter_pressed_time = time.time()

            transcription = transcribe_audio(audio_buffer)
            conversation_history.append({"role": "user", "content": transcription})

            audio_queue = AudioQueue()
            response_text = stream_claude_and_synthesize_ws(conversation_history, audio_queue)
            conversation_history.append({"role": "assistant", "content": response_text})

            audio_queue.wait_until_done()

            if audio_queue.first_audio_time:
                time_to_first_audio = audio_queue.first_audio_time - enter_pressed_time
                print(f"首个音频时间：{time_to_first_audio:.2f}s\n")
    except KeyboardInterrupt:
        print("\n\n正在退出...")


if __name__ == "__main__":
    main()
