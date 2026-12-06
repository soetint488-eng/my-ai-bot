#!/usr/bin/env bash
set -e

pip install -r requirements.txt

mkdir -p /opt/render/project/src/whisper_bin /opt/render/project/src/models

if [ ! -f /opt/render/project/src/whisper_bin/whisper-cli ]; then
  git clone --depth 1 https://github.com/ggerganov/whisper.cpp.git /tmp/whisper.cpp
  cmake -B /tmp/whisper.cpp/build -S /tmp/whisper.cpp -DWHISPER_BUILD_EXAMPLES=ON
  cmake --build /tmp/whisper.cpp/build --target whisper-cli -j2
  cp /tmp/whisper.cpp/build/bin/whisper-cli /opt/render/project/src/whisper_bin/whisper-cli
  chmod +x /opt/render/project/src/whisper_bin/whisper-cli
fi

if [ ! -f /opt/render/project/src/models/ggml-base.bin ]; then
  curl -L --fail --retry 3 -o /opt/render/project/src/models/ggml-base.bin \
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin"
fi
