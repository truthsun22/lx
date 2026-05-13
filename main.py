from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import create_engine, text, MetaData, Table, Column, Integer, String, DateTime, Index, false
from sqlalchemy.pool import QueuePool
import os
import datetime
import json
import logging
from logging.handlers import TimedRotatingFileHandler
import glob
import requests
import zipfile
import traceback
import urllib.parse

from starlette.staticfiles import StaticFiles

app = FastAPI()

API_KEY = os.getenv("API_KEY", "deepNature#123456")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 显式加上 "null"
    # allow_origins=["http://localhost:8071", "http://127.0.0.1:8071", "http://192.168.1.184:8071"],
    allow_credentials=False,  # 注意：如果是 null 源，通常建议设为 False
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "Content-Type", "Cache-Control"]
)

# 挂载静态文件目录
static_dir = os.path.join(os.path.dirname(__file__), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")

@app.middleware("http")
async def api_key_middleware(request, call_next):
    # 允许 OPTIONS 请求通过（CORS 预检请求）
    if request.method == "OPTIONS":
        response = await call_next(request)
        return response

    api_key = request.headers.get("authorization")

    # 排除静态文件和测试页面
    path = request.url.path
    if path.startswith("/static/") or path == "/favicon.ico" or path.startswith("/preview_file"):
        response = await call_next(request)
        return response

    if api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Unauthorized: Invalid API Key")
    response = await call_next(request)
    return response

RAG_URL = os.getenv("RAG_URL", "http://192.168.1.184:8070/")
# RAG_URL = os.getenv("RAG_URL", "http://127.0.0.1:8070/")
ROOT_PATH = os.getenv("ROOT_PATH", "/app/")

# DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
DB_HOST = os.getenv("DB_HOST", "192.168.1.184")
DB_PORT = os.getenv("DB_PORT", "5433")
DB_USER = os.getenv("DB_USER", "root")
DB_PASSWORD = os.getenv("DB_PASSWORD", "Password123%40postgres")
DB_NAME = os.getenv("DB_NAME", "maxkb")

DATABASE_URL = f"postgresql://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"

engine = create_engine(
    DATABASE_URL,
    poolclass=QueuePool,
    pool_size=20,
    max_overflow=10,
    pool_timeout=30,
    pool_recycle=1800,
    echo=False
)

metadata = MetaData()

def setup_logger():
    """设置日志记录器，按天分割，最多保留7天"""
    log_path = os.path.join(ROOT_PATH, "logs")
    if not os.path.exists(log_path):
        os.makedirs(log_path)
    
    logger = logging.getLogger('analysis_logger')
    logger.setLevel(logging.DEBUG)
    
    # 避免重复添加handler
    if logger.handlers:
        return logger
    
    # 创建按天分割的日志处理器
    log_file = os.path.join(log_path, "analysis.log")
    file_handler = TimedRotatingFileHandler(
        filename=log_file,
        when='midnight',
        interval=1,
        backupCount=7,
        encoding='utf-8'
    )
    file_handler.setLevel(logging.INFO)
    
    # 创建控制台处理器
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.DEBUG)
    
    # 设置日志格式
    formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    file_handler.setFormatter(formatter)
    console_handler.setFormatter(formatter)
    
    # 添加处理器到logger
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    
    # 清理超过7天的日志文件
    cleanup_old_logs(log_path)
    
    return logger

def cleanup_old_logs(log_path):
    """清理超过7天的日志文件"""
    try:
        pattern = os.path.join(log_path, "analysis.log.*")
        files = glob.glob(pattern)
        cutoff_date = datetime.datetime.now() - datetime.timedelta(days=7)

        for file in files:
            # 获取文件的修改时间
            mod_time = datetime.datetime.fromtimestamp(os.path.getmtime(file))
            if mod_time < cutoff_date:
                os.remove(file)
    except Exception as e:
        print(f"清理旧日志文件时出错: {e}")

lx_analysis = Table(
    "lx_analysis",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("business_id", String(100), unique=True, nullable=False),
    Column("business_type", String(50), nullable=False),
    Column("save_path", String(500)),
    Column("chat_id", String(100)),
    Column("content", String),
    Column("upload_file", String),
    Column("is_deleted", Integer, default=0, server_default="0"),
    Column("create_time", DateTime, default=datetime.datetime.now),
    Column("update_time", DateTime, default=datetime.datetime.now, onupdate=datetime.datetime.now),
    Index('idx_business_id', 'business_id')
)

# 初始化日志记录器
logger = setup_logger()

def init_database():
    logger.info("开始初始化数据库")
    # 立即刷新日志到文件
    for handler in logger.handlers:
        handler.flush()
    
    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'lx_analysis')"))
            exists = result.scalar()
            if not exists:
                metadata.create_all(engine)
                conn.commit()
                logger.info("表 lx_analysis 创建成功")
                for handler in logger.handlers:
                    handler.flush()
            else:
                logger.info("表 lx_analysis 已存在")
                for handler in logger.handlers:
                    handler.flush()
    except Exception as e:
        logger.error(f"数据库初始化失败: {str(e)}", exc_info=True)
        # 确保错误日志被刷新到文件
        for handler in logger.handlers:
            handler.flush()
        raise  # 重新抛出异常,因为数据库初始化失败应该阻止应用启动




@app.post("/save_analysis")
def save_analysis(ai_analysis: str, app_name: str, business_name: str, chat_id: str = Query(...), file_array: str = Query(None)):
    try:

        if not ai_analysis or not ai_analysis.strip():
            return {"code": 400, "message": "ai_analysis 参数不能为空"}

        if not app_name or not app_name.strip():
            return {"code": 400, "message": "app_name 参数不能为空"}

        if not business_name or not business_name.strip():
            return {"code": 400, "message": "business_name 参数不能为空"}

        if not chat_id or not chat_id.strip():
            return {"code": 400, "message": "chat_id 参数不能为空"}

        if not file_array or not file_array.strip():
            return {"code": 400, "message": "file_array 参数不能为空"}

        logger.info(f"开始处理分析请求 - app_name: {app_name}, business_name: {business_name}, chat_id: {chat_id}")

        save_path = os.path.join(ROOT_PATH, "ai_analysis")
        today = datetime.datetime.now()
        date_folder = today.strftime("%Y%m%d")
        timestamp = today.strftime("%Y%m%d%H%M%S%f")[:-3]

        business_type = business_name
        business_id = f"{business_type}_{timestamp}"

        folder_name = f"{app_name}_{business_name}_{timestamp}"
        full_path = os.path.join(save_path, date_folder, folder_name)

        if not os.path.exists(full_path):
            os.makedirs(full_path)
            logger.info(f"创建目录: {full_path}")

        file_name = f"{folder_name}.txt"
        txt_file_path = os.path.join(full_path, file_name)

        ai_analysis_json = json.loads(ai_analysis)
        # 确保 ai_analysis_json 是字典类型
        if isinstance(ai_analysis_json, str):
            # 如果仍然是字符串，尝试再次解析
            try:
                ai_analysis_json = json.loads(ai_analysis_json)
            except json.JSONDecodeError:
                # 如果还是无法解析，创建一个新的字典
                ai_analysis_json = {"content": ai_analysis_json}

        # 确保 ai_analysis_json 是字典后再进行赋值
        if isinstance(ai_analysis_json, dict):
            ai_analysis_json["business_id"] = business_id
        else:
            # 如果不是字典，创建一个包含原始内容和business_id的新字典
            ai_analysis_json = {"content": ai_analysis_json, "business_id": business_id}

        ai_analysis_json["business_id"] = business_id

        with open(txt_file_path, "w", encoding="utf-8") as f:
            f.write(json.dumps(ai_analysis_json, ensure_ascii=False))
        logger.info(f"分析结果已保存到文件: {txt_file_path}")

        download_failed_count = 0
        download_success_count = 0
        total_files = 0
        upload_file_json = None

        if file_array:
            try:
                files_list = json.loads(file_array)
                logger.info(f"开始下载 {len(files_list)} 个文件")
            except json.JSONDecodeError as e:
                logger.warning(f"标准JSON解析失败，尝试使用ast.literal_eval: {str(e)}")
                try:
                    import ast
                    files_list = ast.literal_eval(file_array)
                    logger.info(f"使用ast.literal_eval成功解析，共 {len(files_list)} 个文件")
                except Exception as e2:
                    logger.error(f"解析file_array失败，两种方式都失败: {str(e2)}")
                    files_list = []

            if file_array:
                try:
                    files_list = json.loads(file_array)
                    logger.info(f"开始下载 {len(files_list)} 个文件")
                except json.JSONDecodeError as e:
                    logger.warning(f"标准JSON解析失败，尝试使用ast.literal_eval: {str(e)}")
                    try:
                        import ast
                        files_list = ast.literal_eval(file_array)
                        logger.info(f"使用ast.literal_eval成功解析，共 {len(files_list)} 个文件")
                    except Exception as e2:
                        logger.error(f"解析file_array失败，两种方式都失败: {str(e2)}")
                        files_list = []

                upload_file_json = json.dumps(files_list, ensure_ascii=False)
                total_files = len(files_list) if files_list else 0

                if files_list:
                    try:

                        for file_info in files_list:
                            try:
                                file_url = file_info.get('url', '')
                                file_name_download = file_info.get('name', '')

                                if not file_url or not file_name_download:
                                    logger.warning(f"文件信息不完整，跳过: {file_info}")
                                    download_failed_count += 1
                                    continue

                                full_file_url = RAG_URL.rstrip('/') + '/' + file_url.lstrip('/')
                                logger.info(f"正在下载文件: {full_file_url}")

                                response = requests.get(full_file_url, timeout=30)
                                response.raise_for_status()

                                download_path = os.path.join(full_path, file_name_download)
                                with open(download_path, 'wb') as f:
                                    f.write(response.content)

                                logger.info(f"文件下载成功: {download_path}")
                                download_success_count += 1
                            except Exception as e:
                                logger.error(f"下载文件失败 {file_info}: {str(e)}", exc_info=True)
                                download_failed_count += 1

                        logger.info(f"所有文件下载完成 - 成功: {download_success_count}, 失败: {download_failed_count}")
                    except Exception as e:
                        logger.error(f"处理文件下载时出错: {str(e)}", exc_info=True)
                        download_failed_count = total_files

        with engine.connect() as conn:
            insert_stmt = lx_analysis.insert().values(
                business_id=business_id,
                business_type=business_type,
                save_path=full_path,
                chat_id=chat_id,
                content=json.dumps(ai_analysis_json, ensure_ascii=False),
                upload_file=upload_file_json,
                create_time=today,
                update_time=today
            )
            conn.execute(insert_stmt)
            conn.commit()
            logger.info(f"分析记录已保存到数据库 - business_id: {business_id}")

        logger.info(f"分析请求处理完成 - business_id: {business_id}")

        logger.info(f"开始打包zip - business_id: {business_id}")
        zip_path = os.path.join(full_path, f"{folder_name}.zip")
        try:
            with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                for root_dir, dirs, files in os.walk(full_path):
                    for file in files:
                        if file.endswith('.zip'):
                            continue
                        file_path = os.path.join(root_dir, file)
                        arcname = os.path.relpath(file_path, full_path)
                        zipf.write(file_path, arcname)
                        logger.info(f"已添加到zip: {arcname}")

            logger.info(f"zip文件创建成功: {zip_path}")
        except Exception as e:
            logger.error(f"创建zip文件失败: {str(e)}", exc_info=True)

        if download_failed_count > 0:
            error_message = f"共{total_files}个文件，成功{download_success_count}个，处理失败{download_failed_count}个"
            return {"code": 201, "message": error_message, "data": ai_analysis_json}

        return {"code": 200, "message": "成功", "data": ai_analysis_json}
    except json.JSONDecodeError as e:
        logger.error(f"JSON解析错误: {str(e)}")
        return {"code": 500, "message": f"JSON解析错误: {str(e)}"}
    except Exception as e:
        print(traceback.format_exc())
        logger.error(f"处理分析请求时发生错误: {str(e)}", exc_info=True)
        return {"code": 500, "message": str(e)}


@app.get("/download_analysis")
def download_analysis(business_id: str = Query(...)):
    try:
        if not business_id or not business_id.strip():
            return {"code": 400, "message": "business_id 参数不能为空"}

        logger.info(f"开始处理下载请求 - business_id: {business_id}")

        with engine.connect() as conn:
            query = text("SELECT save_path FROM lx_analysis WHERE business_id = :business_id")
            result = conn.execute(query, {"business_id": business_id})
            row = result.fetchone()

            if not row:
                logger.warning(f"未找到business_id对应的记录: {business_id}")
                return {"code": 404, "message": f"未找到business_id为 {business_id} 的记录"}

            # 使用 _mapping 或命名访问方式更安全
            save_path = row._mapping['save_path'] if hasattr(row, '_mapping') else row[0]
            logger.info(f"从数据库获取到 save_path: {save_path}")

        folder_name = os.path.basename(save_path)
        zip_file_path = os.path.join(save_path, f"{folder_name}.zip")

        if not os.path.exists(zip_file_path):
            logger.info(f"zip文件不存在，开始打包: {save_path}")

            if not os.path.exists(save_path):
                logger.error(f"保存路径不存在: {save_path}")
                return {"code": 404, "message": f"保存路径不存在: {save_path}"}

            try:
                with zipfile.ZipFile(zip_file_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                    for root, dirs, files in os.walk(save_path):
                        for file in files:
                            file_path = os.path.join(root, file)
                            arcname = os.path.relpath(file_path, save_path)
                            if arcname != f"{folder_name}.zip":
                                zipf.write(file_path, arcname)
                logger.info(f"zip文件打包成功: {zip_file_path}")
            except Exception as e:
                logger.error(f"打包zip文件失败: {str(e)}", exc_info=True)
                return {"code": 500, "message": f"打包zip文件失败: {str(e)}"}

        logger.info(f"开始下载zip文件: {zip_file_path}")

        # 处理中文文件名编码问题
        encoded_filename = urllib.parse.quote(f"{folder_name}.zip")

        return FileResponse(
            path=zip_file_path,
            filename=f"{folder_name}.zip",
            media_type='application/zip',
            headers={
                'Content-Disposition': f'attachment; filename*=UTF-8\'\'{encoded_filename}'
            }
        )

    except Exception as e:
        logger.error(f"下载zip文件时发生错误: {str(e)}", exc_info=True)
        return {"code": 500, "message": str(e)}

@app.get("/query_analysis")
def query_analysis(
    business_id: str = Query(None),
    business_type: str = Query(None),
    start_time: str = Query(None),
    end_time: str = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1),
    order_by: str = Query("desc", regex="^(asc|desc)$")
):
    try:
        offset = (page - 1) * page_size

        query = text("""
            SELECT id, business_id, business_type, chat_id, content, create_time, update_time
            FROM lx_analysis
            WHERE is_deleted = 0
        """)

        params = {}

        if business_id:
            query = text(str(query) + " AND business_id = :business_id")
            params["business_id"] = business_id

        if business_type:
            query = text(str(query) + " AND business_type = :business_type")
            params["business_type"] = business_type

        # 解析并验证日期参数
        if start_time and start_time.strip():
            try:
                parsed_start_time = datetime.datetime.fromisoformat(start_time.replace('Z', '+00:00'))
                query = text(str(query) + " AND create_time >= :start_time")
                params["start_time"] = parsed_start_time
            except ValueError:
                return {"code": 400, "message": f"Invalid start_time format: {start_time}"}

        if end_time and end_time.strip():
            try:
                parsed_end_time = datetime.datetime.fromisoformat(end_time.replace('Z', '+00:00'))
                query = text(str(query) + " AND create_time <= :end_time")
                params["end_time"] = parsed_end_time
            except ValueError:
                return {"code": 400, "message": f"Invalid end_time format: {end_time}"}

        sort_order = "DESC" if order_by == "desc" else "ASC"
        query = text(str(query) + f" ORDER BY create_time {sort_order} LIMIT :limit OFFSET :offset")
        params["limit"] = page_size
        params["offset"] = offset

        count_query = text("""
            SELECT COUNT(*) FROM lx_analysis WHERE is_deleted = 0
        """)

        count_params = {}

        if business_id:
            count_query = text(str(count_query) + " AND business_id = :business_id")
            count_params["business_id"] = business_id

        if business_type:
            count_query = text(str(count_query) + " AND business_type = :business_type")
            count_params["business_type"] = business_type

        # 解析并验证日期参数用于计数查询
        if start_time and start_time.strip():
            try:
                parsed_start_time = datetime.datetime.fromisoformat(start_time.replace('Z', '+00:00'))
                count_query = text(str(count_query) + " AND create_time >= :start_time")
                count_params["start_time"] = parsed_start_time
            except ValueError:
                pass  # 如果解析失败，忽略该条件

        if end_time and end_time.strip():
            try:
                parsed_end_time = datetime.datetime.fromisoformat(end_time.replace('Z', '+00:00'))
                count_query = text(str(count_query) + " AND create_time <= :end_time")
                count_params["end_time"] = parsed_end_time
            except ValueError:
                pass  # 如果解析失败，忽略该条件

        with engine.connect() as conn:
            count_result = conn.execute(count_query, count_params)
            total = count_result.scalar()

            result = conn.execute(query, params)
            records = []
            for row in result:
                records.append({
                    "id": row[0],
                    "business_id": row[1],
                    "business_type": row[2],
                    "chat_id": row[3],
                    "content": row[4],
                    "create_time": row[5],
                    "update_time": row[6]
                })

        total_pages = (total + page_size - 1) // page_size

        return {
            "code": 200,
            "message": "成功",
            "data": records,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages
            }
        }
    except Exception as e:
        return {"code": 500, "message": str(e)}


@app.get("/get_analysis_content")
def get_analysis_content(business_id: str = Query(...)):
    try:
        if not business_id or not business_id.strip():
            return {"code": 400, "message": "business_id 参数不能为空"}

        logger.info(f"开始查询分析内容 - business_id: {business_id}")

        with engine.connect() as conn:
            query = text("SELECT content FROM lx_analysis WHERE business_id = :business_id")
            result = conn.execute(query, {"business_id": business_id})
            row = result.fetchone()

            if not row:
                logger.warning(f"未找到business_id对应的记录: {business_id}")
                return {"code": 404, "message": f"未找到business_id为 {business_id} 的记录"}

            content = row[0]

        logger.info(f"成功获取分析内容 - business_id: {business_id}")

        try:
            content_json = json.loads(content)
            return {"code": 200, "message": "成功", "data": content_json}
        except json.JSONDecodeError:
            return {"code": 200, "message": "成功", "data": content}

    except Exception as e:
        logger.error(f"查询分析内容时发生错误: {str(e)}", exc_info=True)
        return {"code": 500, "message": str(e)}

# 获取分析详情
@app.get("/get_analysis_detail")
def get_analysis_detail(business_id: str = Query(...)):
    try:
        if not business_id or not business_id.strip():
            return {"code": 400, "message": "business_id 参数不能为空"}

        logger.info(f"开始查询分析详情 - business_id: {business_id}")

        with engine.connect() as conn:
            query = text("""
                SELECT id, business_id, business_type, save_path, chat_id, content, upload_file, create_time, update_time 
                FROM lx_analysis 
                WHERE business_id = :business_id AND is_deleted = 0
            """)
            result = conn.execute(query, {"business_id": business_id})
            row = result.fetchone()

            if not row:
                logger.warning(f"未找到business_id对应的记录: {business_id}")
                return {"code": 404, "message": f"未找到business_id为 {business_id} 的记录"}

            record = {
                "id": row[0],
                "business_id": row[1],
                "business_type": row[2],
                "content": row[5],
                "create_time": row[7],
                "update_time": row[8]
            }

        save_path = row[3]
        media_files = []

        if save_path and os.path.exists(save_path):
            image_extensions = {'.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.svg'}
            pdf_extension = '.pdf'

            for root, dirs, files in os.walk(save_path):
                for file in files:
                    file_ext = os.path.splitext(file)[1].lower()

                    if file_ext in image_extensions or file_ext == pdf_extension:
                        full_path = os.path.join(root, file)
                        file_type = 'image' if file_ext in image_extensions else 'pdf'

                        media_files.append({
                            'filename': file,
                            'type': file_type,
                            'extension': file_ext,
                            'path': full_path
                        })

        logger.info(f"找到 {len(media_files)} 个媒体文件 - business_id: {business_id}")

        record["media_files"] = media_files
        record["total_media"] = len(media_files)

        return {
            "code": 200,
            "message": "成功",
            "data": record
        }

    except Exception as e:
        logger.error(f"查询分析详情时发生错误: {str(e)}", exc_info=True)
        return {"code": 500, "message": str(e)}

# 预览文件
@app.get("/preview_file")
def preview_file(file_path: str = Query(...)):
    try:
        if not file_path or not file_path.strip():
            return {"code": 400, "message": "file_path 参数不能为空"}

        logger.info(f"开始预览文件 - file_path: {file_path}")

        if not os.path.exists(file_path):
            logger.error(f"文件不存在: {file_path}")
            return {"code": 404, "message": f"文件不存在"}

        filename = os.path.basename(file_path)
        file_ext = os.path.splitext(filename)[1].lower()

        media_type_map = {
            '.pdf': 'application/pdf',
            '.jpg': 'image/jpeg',
            '.jpeg': 'image/jpeg',
            '.png': 'image/png',
            '.gif': 'image/gif',
            '.bmp': 'image/bmp',
            '.webp': 'image/webp',
            '.svg': 'image/svg+xml'
        }

        media_type = media_type_map.get(file_ext, 'application/octet-stream')

        encoded_filename = urllib.parse.quote(filename)

        return FileResponse(
            path=file_path,
            media_type=media_type,
            headers={
                'Content-Disposition': f'inline; filename*=UTF-8\'\'{encoded_filename}',
                'Cache-Control': 'public, max-age=3600'
            }
        )

    except Exception as e:
        logger.error(f"预览文件时发生错误: {str(e)}", exc_info=True)
        return {"code": 500, "message": str(e)}

@app.post("/update_analysis_content")
async def update_analysis_content(business_id: str = Query(...), request: Request = None):
    try:
        if not business_id or not business_id.strip():
            return {"code": 400, "message": "business_id 参数不能为空"}

        logger.info(f"开始更新分析内容 - business_id: {business_id}")

        # 从请求体中直接获取原始JSON数据
        body_bytes = await request.body()
        body_text = body_bytes.decode('utf-8')

        if not body_text or not body_text.strip():
            return {"code": 400, "message": "请求体不能为空"}

        # 验证新的content是否为有效的JSON
        try:
            content_json = json.loads(body_text)
        except json.JSONDecodeError as e:
            logger.error(f"新的content不是有效的JSON格式: {str(e)}")
            return {"code": 400, "message": f"新的content不是有效的JSON格式: {str(e)}"}

        with engine.connect() as conn:
            # 首先查询记录是否存在以及获取save_path
            query = text("SELECT id, save_path FROM lx_analysis WHERE business_id = :business_id")
            result = conn.execute(query, {"business_id": business_id})
            row = result.fetchone()

            if not row:
                logger.warning(f"未找到business_id对应的记录: {business_id}")
                return {"code": 404, "message": f"未找到business_id为 {business_id} 的记录"}

            record_id = row[0]
            save_path = row[1]

            # 更新数据库中的content字段
            update_stmt = text("""
                UPDATE lx_analysis 
                SET content = :new_content, update_time = :update_time 
                WHERE business_id = :business_id
            """)
            conn.execute(update_stmt, {
                "new_content": body_text,
                "update_time": datetime.datetime.now(),
                "business_id": business_id
            })
            conn.commit()
            logger.info(f"数据库中的content已更新 - business_id: {business_id}")

        # 如果存在save_path，则删除旧的zip和txt文件并重新生成txt
        if save_path and os.path.exists(save_path):
            folder_name = os.path.basename(save_path)
            txt_file_path = os.path.join(save_path, f"{folder_name}.txt")
            zip_file_path = os.path.join(save_path, f"{folder_name}.zip")

            # 删除旧的txt文件
            if os.path.exists(txt_file_path):
                os.remove(txt_file_path)
                logger.info(f"已删除旧的txt文件: {txt_file_path}")

            # 删除旧的zip文件
            if os.path.exists(zip_file_path):
                os.remove(zip_file_path)
                logger.info(f"已删除旧的zip文件: {zip_file_path}")

            # 重新生成txt文件
            with open(txt_file_path, "w", encoding="utf-8") as f:
                f.write(body_text)
            logger.info(f"新的分析结果已保存到文件: {txt_file_path}")

        logger.info(f"分析内容更新完成 - business_id: {business_id}")
        return {"code": 200, "message": "成功", "data": content_json}

    except Exception as e:
        logger.error(f"更新分析内容时发生错误: {str(e)}", exc_info=True)
        return {"code": 500, "message": str(e)}


@app.delete("/delete_analysis")
def delete_analysis(business_id: str = Query(...)):
    try:
        if not business_id or not business_id.strip():
            return {"code": 400, "message": "business_id 参数不能为空"}

        logger.info(f"开始处理删除请求 - business_id: {business_id}")

        with engine.connect() as conn:
            # 首先查询记录是否存在以及获取save_path
            query = text("SELECT id, save_path FROM lx_analysis WHERE business_id = :business_id AND is_deleted = 0")
            result = conn.execute(query, {"business_id": business_id})
            row = result.fetchone()

            if not row:
                logger.warning(f"未找到business_id对应的记录: {business_id}")
                return {"code": 404, "message": f"未找到business_id为 {business_id} 的记录"}

            # 逻辑删除：将 is_deleted 字段设置为 1
            update_stmt = text("UPDATE lx_analysis SET is_deleted = 1, update_time = :update_time WHERE business_id = :business_id")
            conn.execute(update_stmt, {"update_time": datetime.datetime.now(), "business_id": business_id})
            conn.commit()
            logger.info(f"数据库记录已逻辑删除 - business_id: {business_id}")

        logger.info(f"删除操作完成 - business_id: {business_id}")
        return {"code": 200, "message": "删除成功"}

    except Exception as e:
        logger.error(f"删除分析记录时发生错误: {str(e)}", exc_info=True)
        return {"code": 500, "message": str(e)}


init_database()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8071)
