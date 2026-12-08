FROM python:3.11-slim

ENV DEBIAN_FRONTEND=noninteractive
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    cmake \
    git \
    curl \
    ca-certificates \
    ffmpeg \
    fonts-noto-core \
    fonts-noto-extra \
    && rm -rf /var/lib/apt/lists/*

# whisper.cpp build (portable CPU flags to prevent SIGILL / exit code -4 on Render)
RUN git clone --depth 1 https://github.com/ggerganov/whisper.cpp.git /root/whisper.cpp \
    && cmake -B /root/whisper.cpp/build -S /root/whisper.cpp \
       -DWHISPER_BUILD_EXAMPLES=ON \
       -DGGML_NATIVE=OFF \
    && cmake --build /root/whisper.cpp/build --target whisper-cli -j 2

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .

# Linux Noto Sans Myanmar font path ကို ညှိခြင်း
RUN mkdir -p /system/fonts && \
    FONT_SRC=$(find /usr/share/fonts -iname "*NotoSansMyanmar*" | head -n 1) && \
    if [ -n "$FONT_SRC" ]; then ln -sf "$FONT_SRC" /system/fonts/NotoSansMyanmar-Regular.otf; fi

CMD ["python", "-u", "bot.py"]
