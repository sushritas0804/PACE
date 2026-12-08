
from fastapi import FastAPI, HTTPException

app = FastAPI(title="PACE Exam Portal")

exams = [
    {"id": 1, "name": "Python Programming"},
    {"id": 2, "name": "Kubernetes"},
    {"id": 3, "name": "Cloud Computing"}
]

@app.get("/")
def home():
    return {"message": "PACE Exam Portal is running"}

@app.get("/health")
def health():
    return {"status": "healthy"}

@app.get("/exams")
def get_exams():
    return {"exams": exams}

@app.get("/exams/{exam_id}")
def get_exam(exam_id: int):
    for exam in exams:
        if exam["id"] == exam_id:
            return exam
    raise HTTPException(status_code=404, detail="Exam not found")

