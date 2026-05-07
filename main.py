from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import create_engine, text, MetaData, Table, Column, Integer, String, DateTime
from sqlalchemy.pool import QueuePool
import os
import datetime
import json

app = FastAPI()

API_KEY = "your_secret_api_key_here"

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

DATABASE_URL = "postgresql://postgres:123456@192.168.1.184:5433/maxkb"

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

lx_analysis = Table(
    "lx_analysis",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("business_id", String(100), unique=True, nullable=False),
    Column("business_type", String(50), nullable=False),
    Column("save_path", String(500)),
    Column("file_name", String(200)),
    Column("chat_id", String(100)),
    Column("content", String),
    Column("create_time", DateTime, default=datetime.datetime.now),
    Column("update_time", DateTime, default=datetime.datetime.now, onupdate=datetime.datetime.now)
)

def init_database():
    with engine.connect() as conn:
        result = conn.execute(text("SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'lx_analysis')"))
        exists = result.scalar()
        if not exists:
            metadata.create_all(engine)
            conn.commit()
            print("Table lx_analysis created successfully")
        else:
            print("Table lx_analysis already exists")

@app.middleware("http")
async def api_key_middleware(request, call_next):
    api_key = request.headers.get("api_key")
    if api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Unauthorized: Invalid API Key")
    response = await call_next(request)
    return response

@app.post("/save_question")
def save_question(ai_question: str, app_name: str, business_name: str, chat_id: str = Query(...)):
    try:
        root_path = "E:/opt/maxkb/app/ai_question_log/"
        today = datetime.datetime.now()
        date_folder = today.strftime("%Y%m%d")
        timestamp = today.strftime("%Y%m%d%H%M%S%f")[:-3]
        
        business_type = business_name
        business_id = f"{business_type}_{timestamp}"
        
        file_name = f"{app_name}_{business_name}_{timestamp}.log"
        full_path = os.path.join(root_path, date_folder)
        
        if not os.path.exists(full_path):
            os.makedirs(full_path)
        
        file_path = os.path.join(full_path, file_name)
        
        ai_question_json = json.loads(ai_question)
        ai_question_json["business_id"] = business_id
        ai_question_json["file_name"] = file_name
        
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(json.dumps(ai_question_json, ensure_ascii=False))
        
        with engine.connect() as conn:
            insert_stmt = lx_analysis.insert().values(
                business_id=business_id,
                business_type=business_type,
                save_path=file_path,
                file_name=file_name,
                chat_id=chat_id,
                content=json.dumps(ai_question_json, ensure_ascii=False),
                create_time=today,
                update_time=today
            )
            conn.execute(insert_stmt)
            conn.commit()
        
        return {"code": 200, "message": "成功", "business_id": business_id}
    except json.JSONDecodeError as e:
        return {"code": 500, "message": f"JSON解析错误: {str(e)}"}
    except Exception as e:
        return {"code": 500, "message": str(e)}

@app.get("/query_analysis")
def query_analysis(
    business_type: str = Query(None),
    start_time: datetime.datetime = Query(None),
    end_time: datetime.datetime = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1)
):
    try:
        offset = (page - 1) * page_size
        
        query = text("""
            SELECT id, business_id, business_type, save_path, file_name, chat_id, content, create_time, update_time
            FROM lx_analysis
            WHERE 1=1
        """)
        
        params = {}
        
        if business_type:
            query = text(str(query) + " AND business_type = :business_type")
            params["business_type"] = business_type
        
        if start_time:
            query = text(str(query) + " AND create_time >= :start_time")
            params["start_time"] = start_time
        
        if end_time:
            query = text(str(query) + " AND create_time <= :end_time")
            params["end_time"] = end_time
        
        query = text(str(query) + " ORDER BY create_time DESC LIMIT :limit OFFSET :offset")
        params["limit"] = page_size
        params["offset"] = offset
        
        count_query = text("""
            SELECT COUNT(*) FROM lx_analysis WHERE 1=1
        """)
        
        count_params = {}
        if business_type:
            count_query = text(str(count_query) + " AND business_type = :business_type")
            count_params["business_type"] = business_type
        
        if start_time:
            count_query = text(str(count_query) + " AND create_time >= :start_time")
            count_params["start_time"] = start_time
        
        if end_time:
            count_query = text(str(count_query) + " AND create_time <= :end_time")
            count_params["end_time"] = end_time
        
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
                    "save_path": row[3],
                    "file_name": row[4],
                    "chat_id": row[5],
                    "content": row[6],
                    "create_time": row[7],
                    "update_time": row[8]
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

init_database()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
