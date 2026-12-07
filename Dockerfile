FROM python:3.11-slim

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONUNBUFFERED=1
ENV HOME=/root

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    cmake \
    git \
    curl \
    ffmpeg \
    fonts-noto-core \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /system/fonts && \
    NOTO_MM=$(find /usr/share/fonts -name "*NotoSansMyanmar*" -type f | head -n 1) && \
    if [ -n "$NOTO_MM" ]; then ln -sf "$NOTO_MM" /system/fonts/NotoSansMyanmar-Regular.otf; fi

RUN git clone --depth 1 https://github.com/ggerganov/whisper.cpp.git /root/whisper.cpp && \
    cmake -S /root/whisper.cpp -B /root/whisper.cpp/build -DWHISPER_BUILD_EXAMPLES=ON && \
    cmake --build /root/whisper.cpp/build -j$(nproc) --target whisper-cli

WORKDIR /app
COPY . /app

RUN pip install --no-cache-dir \
    python-telegram-bot \
    requests \
    urllib3 \
    deep-translator \
    nest_asyncio

CMD ["python", "bot.py"]
