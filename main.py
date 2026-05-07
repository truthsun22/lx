from fastapi import FastAPI
import os
import datetime

app = FastAPI()

@app.post("/save_question")
def save_question(ai_question: str, app_name: str, business_name: str):
    try:
        root_path = "E:/opt/maxkb/app/ai_question_log/"
        today = datetime.datetime.now()
        date_folder = today.strftime("%Y%m%d")
        timestamp = today.strftime("%Y%m%d%H%M%S%f")[:-3]
        file_name = f"{app_name}_{business_name}_{timestamp}.log"
        full_path = os.path.join(root_path, date_folder)
        
        if not os.path.exists(full_path):
            os.makedirs(full_path)
        
        file_path = os.path.join(full_path, file_name)
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(ai_question)
        
        return {"code": 200, "message": "成功"}
    except Exception as e:
        return {"code": 500, "message": str(e)}