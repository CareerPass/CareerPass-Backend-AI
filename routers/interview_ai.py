import os
import json
import logging
from typing import List, Dict, Any, Union
from datetime import datetime

from pydantic import BaseModel, Field, ValidationError, field_validator
from fastapi import FastAPI, HTTPException, APIRouter
import openai
from openai import OpenAI

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# ==============================================================================
# 1. 라우터 객체 생성 및 클라이언트 초기화
# ==============================================================================

interview_router = APIRouter()

INTERVIEW_KEY = os.environ.get("INTERVIEW_OPENAI_KEY")
CUSTOM_FINETUNED_MODEL_ID = os.environ.get("INTERVIEW_FINEDTUNED_MODEL_ID")

try:
    client = OpenAI(api_key=INTERVIEW_KEY)
    print("Interview Router OpenAI 클라이언트 초기화 완료.")
except Exception:
    print("OpenAI API Key 설정 오류. 면접 분석 기능이 비활성화됩니다.")
    client = None

# ==============================================================================
# 2. 데이터 모델 정의 (방어 로직 포함)
# ==============================================================================

class InterviewMeta(BaseModel):
    id: int
    userId: int
    jobApplied: str
    questionId: int

class AnswerDispatch(BaseModel):
    answerId: int = Field(default=0)
    questionText: str
    transcript: str = Field(..., description="STT 결과")
    interviewDuration: int = Field(..., ge=0)
    resumeContent: str
    meta: InterviewMeta

class AnswerAnalysisResult(BaseModel):
    """AI가 좌표(dict)를 뱉어도 문자열로 변환하여 Java로 전달하는 방어 모델"""
    score: int = Field(default=0, ge=0, le=100)
    timeMs: int = Field(default=0)
    improvements: List[str] = Field(default_factory=list)
    strengths: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)

    # 💡 AI가 {"start": 44, "end": 51} 같은 객체를 리스트에 담아 보낼 경우 처리
    @field_validator('improvements', 'strengths', 'risks', mode='before')
    @classmethod
    def ensure_string_list(cls, v):
        if not isinstance(v, list):
            return []
        
        cleaned = []
        for item in v:
            if isinstance(item, dict):
                # 텍스트 내용이 있다면 추출하고, 없다면 대체 문구 삽입
                text_content = item.get('text') or item.get('content') or "좌표 형식의 분석 데이터가 생성되었습니다."
                cleaned.append(str(text_content))
            else:
                cleaned.append(str(item))
        return cleaned

    model_config = {
        "extra": "ignore"  # fluency 등 정의되지 않은 필드는 무시
    }

# ==============================================================================
# 3. 유틸리티 함수 (프롬프트 가이드 강화)
# ==============================================================================

def create_fine_tuning_example(dispatch: AnswerDispatch, analysis: AnswerAnalysisResult) -> Dict[str, Any]:
    # AI가 좌표값을 내뱉지 않도록 시스템 프롬프트에 명시적인 제약을 추가합니다.
    system_prompt = (
        f"당신은 '{dispatch.meta.jobApplied}' 직무의 면접 평가 전문가입니다. "
        "주어진 데이터를 평가하고 반드시 JSON으로 응답하세요. "
        "중요: 모든 리스트(strengths, improvements, risks)는 반드시 단순 문자열 리스트로 작성하세요. "
        "좌표값이나 객체 형태({}, start/end)를 절대로 포함하지 마세요."
    )
    user_content = (
        f"--- 평가 요청 ---\n"
        f"자기소개서: {dispatch.resumeContent}\n"
        f"질문: {dispatch.questionText}\n"
        f"답변: {dispatch.transcript}\n\n"
        f"답변 소요 시간: {dispatch.interviewDuration}초\n\n"
        f"위 내용을 평가하여 score(0-100), timeMs, improvements, strengths, risks를 포함한 JSON을 출력하세요."
    )
    
    return {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content}
        ]
    }

# ==============================================================================
# 4. 면접 분석 핵심 로직
# ==============================================================================

def run_analysis_with_finetuned_model(dispatch: AnswerDispatch) -> AnswerAnalysisResult:
    if not client or not CUSTOM_FINETUNED_MODEL_ID:
        raise HTTPException(status_code=500, detail="OpenAI 설정 혹은 모델 ID가 없습니다.")

    # 프롬프트 생성
    messages = create_fine_tuning_example(dispatch, AnswerAnalysisResult())['messages']

    try:
        logger.info(f"LLM 호출 시작: {CUSTOM_FINETUNED_MODEL_ID}")
        response = client.chat.completions.create(
            model=CUSTOM_FINETUNED_MODEL_ID,
            response_format={"type": "json_object"},
            messages=messages,
            temperature=0.0
        )
        raw_llm_output = response.choices[0].message.content
        logger.info(f"DEBUG: LLM 원본 출력:\n{raw_llm_output}")

        # 1. JSON 문자열을 dict로 변환
        parsed_dict = json.loads(raw_llm_output)
        
        # 2. Pydantic 모델을 통해 데이터 검증 및 변환(field_validator 작동)
        analysis_result = AnswerAnalysisResult.model_validate(parsed_dict)
        
        return analysis_result

    except Exception as e:
        logger.error(f"분석 과정 중 오류 발생: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"면접 분석 중 내부 오류 발생: {type(e).__name__}")

# ==============================================================================
# 5. API 엔드포인트
# ==============================================================================

@interview_router.post("/analysis/interview/run", response_model=AnswerAnalysisResult)
async def analyze_interview_answer(dispatch_data: AnswerDispatch):
    print(f"[{datetime.now()}] 분석 요청: Answer ID {dispatch_data.answerId}")
    return run_analysis_with_finetuned_model(dispatch_data)