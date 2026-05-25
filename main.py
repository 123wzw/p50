import os
import uuid
import logging
import time
import json
import asyncio
from typing import Optional

from fastapi import FastAPI, UploadFile, File, HTTPException, Form, BackgroundTasks, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, FileResponse, StreamingResponse
from pydantic import BaseModel

from config import UPLOAD_DIR, OUTPUT_DIR, ALLOWED_EXTENSIONS, MAX_FILE_SIZE, BASE_DIR, UPLOAD_TIMEOUT
from transcoder import VideoTranscoder
from task_manager import task_manager, TaskStatus

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Video HLS Transcoder", version="2.0.0")

app.mount("/output", StaticFiles(directory=OUTPUT_DIR), name="output")

transcoder = VideoTranscoder()


class UploadResponse(BaseModel):
    success: bool
    message: str
    task_id: Optional[str] = None


class TaskResponse(BaseModel):
    task_id: str
    status: str
    progress: int
    message: str
    created_at: float
    updated_at: float
    result: Optional[dict] = None
    error: Optional[str] = None


def _run_transcode(task_id: str, video_path: str, output_name: str, segment_duration: int, delete_source: bool):
    def on_progress(progress: int):
        task_manager.update_task(
            task_id,
            status=TaskStatus.TRANSCODING,
            progress=progress,
            message=f"转码中... {progress}%"
        )

    def on_complete(result: dict):
        task_manager.update_task(
            task_id,
            status=TaskStatus.COMPLETED,
            progress=100,
            message="转码完成",
            result=result
        )
        if delete_source:
            transcoder.cleanup_source(video_path)

    def on_error(error_msg: str):
        task_manager.update_task(
            task_id,
            status=TaskStatus.FAILED,
            message=f"转码失败: {error_msg}",
            error=error_msg
        )
        if delete_source:
            transcoder.cleanup_source(video_path)

    task_manager.update_task(task_id, status=TaskStatus.TRANSCODING, progress=0, message="开始转码...")

    transcoder.transcode_to_hls_async(
        video_path=video_path,
        output_name=output_name,
        segment_duration=segment_duration,
        progress_callback=on_progress,
        complete_callback=on_complete,
        error_callback=on_error
    )


@app.get("/")
async def root():
    html_path = os.path.join(BASE_DIR, "templates", "index.html")
    if os.path.exists(html_path):
        return FileResponse(html_path)
    return {"message": "Video HLS Transcoder API", "version": "2.0.0"}


@app.get("/health")
async def health_check():
    ffmpeg_available = transcoder._check_ffmpeg()
    return {
        "status": "ok",
        "ffmpeg_available": ffmpeg_available,
        "upload_dir": UPLOAD_DIR,
        "output_dir": OUTPUT_DIR
    }


@app.post("/upload", response_model=UploadResponse)
async def upload_video(
    background_tasks: BackgroundTasks,
    video: UploadFile = File(...),
    output_name: Optional[str] = Form(None),
    segment_duration: int = Form(10),
    delete_source: bool = Form(True)
):
    if not video.filename:
        raise HTTPException(status_code=400, detail="未找到上传文件")

    file_ext = os.path.splitext(video.filename)[1].lower()
    if file_ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件格式: {file_ext}，支持格式: {ALLOWED_EXTENSIONS}"
        )

    video_id = str(uuid.uuid4())
    saved_filename = f"{video_id}{file_ext}"
    saved_path = os.path.join(UPLOAD_DIR, saved_filename)

    task_id = task_manager.create_task(
        filename=video.filename,
        file_size=0,
        output_name=output_name,
        segment_duration=segment_duration,
        delete_source=delete_source
    )

    try:
        task_manager.update_task(task_id, status=TaskStatus.UPLOADING, progress=0, message="文件上传中...")

        file_size = 0
        with open(saved_path, "wb") as buffer:
            while True:
                chunk = await video.read(1024 * 1024)
                if not chunk:
                    break
                file_size += len(chunk)
                if file_size > MAX_FILE_SIZE:
                    os.remove(saved_path)
                    task_manager.update_task(task_id, status=TaskStatus.FAILED, message="文件过大")
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件过大，最大允许 {MAX_FILE_SIZE / (1024*1024)}MB"
                    )
                buffer.write(chunk)

                if file_size % (10 * 1024 * 1024) == 0:
                    logger.info(f"上传进度: {file_size / (1024*1024):.0f}MB")

        logger.info(f"文件已保存: {saved_path}, 大小: {file_size / (1024*1024):.2f}MB")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"文件保存失败: {e}")
        if os.path.exists(saved_path):
            os.remove(saved_path)
        task_manager.update_task(task_id, status=TaskStatus.FAILED, message=f"文件保存失败: {str(e)}")
        raise HTTPException(status_code=500, detail=f"文件保存失败: {str(e)}")

    finally:
        await video.close()

    final_output_name = output_name or video_id

    task_manager.update_task(task_id, status=TaskStatus.UPLOADED, progress=5, message="文件上传完成，等待转码...")

    background_tasks.add_task(
        _run_transcode,
        task_id,
        saved_path,
        final_output_name,
        segment_duration,
        delete_source
    )

    return UploadResponse(
        success=True,
        message="文件上传成功，转码任务已创建",
        task_id=task_id
    )


@app.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task_status(task_id: str):
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return TaskResponse(**task)


@app.get("/tasks")
async def list_tasks():
    tasks = task_manager.get_all_tasks()
    return {"tasks": tasks}


@app.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str):
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    if task["status"] in [TaskStatus.TRANSCODING, TaskStatus.PENDING, TaskStatus.UPLOADING]:
        output_name = task.get("output_name")
        if output_name:
            transcoder.cancel_transcode(output_name)

    task_manager.cancel_task(task_id)
    return {"success": True, "message": "任务已取消"}


@app.get("/tasks/{task_id}/stream")
async def stream_task_status(task_id: str, request: Request):
    task = task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    async def event_generator():
        q = task_manager.subscribe(task_id)
        try:
            last_task = None
            while True:
                if await request.is_disconnected():
                    break

                try:
                    task_data = await asyncio.get_event_loop().run_in_executor(
                        None, lambda: q.get(timeout=1)
                    )
                    last_task = task_data
                except:
                    if last_task:
                        task_data = last_task
                    else:
                        continue

                yield f"data: {json.dumps(task_data, ensure_ascii=False)}\n\n"

                if task_data.get("status") in [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED]:
                    break

                await asyncio.sleep(0.1)
        finally:
            task_manager.unsubscribe(task_id, q)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "Access-Control-Allow-Origin": "*",
        },
    )


@app.get("/videos/{output_name}")
async def get_video_info(output_name: str):
    output_dir = os.path.join(OUTPUT_DIR, output_name)
    m3u8_path = os.path.join(output_dir, "index.m3u8")

    if not os.path.exists(m3u8_path):
        raise HTTPException(status_code=404, detail="视频不存在")

    ts_files = sorted([
        f for f in os.listdir(output_dir)
        if f.endswith(".ts")
    ])

    return {
        "output_name": output_name,
        "m3u8_url": f"/output/{output_name}/index.m3u8",
        "ts_files": ts_files,
        "ts_count": len(ts_files)
    }


@app.get("/videos")
async def list_videos():
    if not os.path.exists(OUTPUT_DIR):
        return {"videos": []}

    videos = []
    for name in os.listdir(OUTPUT_DIR):
        m3u8_path = os.path.join(OUTPUT_DIR, name, "index.m3u8")
        if os.path.exists(m3u8_path):
            ts_files = [
                f for f in os.listdir(os.path.join(OUTPUT_DIR, name))
                if f.endswith(".ts")
            ]
            videos.append({
                "output_name": name,
                "m3u8_url": f"/output/{name}/index.m3u8",
                "ts_count": len(ts_files)
            })

    return {"videos": videos}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8000,
        timeout_keep_alive=UPLOAD_TIMEOUT,
        timeout_notify=UPLOAD_TIMEOUT,
        timeout_graceful_shutdown=UPLOAD_TIMEOUT
    )
