"""Pure metadata for vision model weights (zero ML imports)."""

from __future__ import annotations

YUNET_FILENAME = "face_detection_yunet_2023mar.onnx"
YUNET_URL = (
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
YUNET_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"

LIGHT_ASD_FILENAME = "light_asd_talkset.model"
LIGHT_ASD_URL = (
    "https://raw.githubusercontent.com/Junhua-Liao/Light-ASD/"
    "ed38c232de5efe0261dbd68627c0ade7cdfe14eb/weight/finetuning_TalkSet.model"
)
LIGHT_ASD_SHA256 = "efc375833887eefa9d209dc92810e18519b04c3c73ea35a549f2a7f40b7d94d5"

VISION_MODELS = (
    ("yunet", YUNET_FILENAME, YUNET_URL, YUNET_SHA256),
    ("light-asd", LIGHT_ASD_FILENAME, LIGHT_ASD_URL, LIGHT_ASD_SHA256),
)
