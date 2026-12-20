@echo off
title HayDay Bot - text reading (OCR) setup
cd /d "%~dp0"
set "PYD=%LOCALAPPDATA%\Programs\Python\Python312"
set "PY=%PYD%\python.exe"
if not exist "%PY%" set "PY=py"
echo Installing the text reading library - about 40 MB from pypi.org, takes a minute or two ...
(
echo === %date% %time%
"%PY%" --version
"%PY%" -m pip install --no-deps rapidocr-onnxruntime==1.4.4
"%PY%" -m pip install msvc-runtime onnxruntime==1.19.2 pyclipper shapely pyyaml six pillow tqdm
"%PY%" -c "import rapidocr_onnxruntime,cv2,numpy,onnxruntime;print(chr(79)+chr(67)+chr(82)+chr(32)+chr(79)+chr(75),cv2.__version__,numpy.__version__,onnxruntime.__version__)"
"%PY%" -c "import airtest;print(airtest.__name__,chr(79)+chr(75))"
echo === finished
) > ocr_install.txt 2>&1
