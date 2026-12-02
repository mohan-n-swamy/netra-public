# 2026 Multimodal VLM SOP & PPE Compliance Auditing Research

Traditional YOLO bounding-box detectors answer *"is a helmet in the frame?"* but fail on contextual SOP nuances (*"is the ID badge worn visibly on the collar, uniform unwrinkled, and nitrile gloves intact?"*). In 2026, multimodal Vision-Language Models (`GPT-4o`, `Gemini 2.5 Pro`, local `Qwen2.5-VL`) solve fine-grained visual SOP rubrics at pennies per audit — provided four production guardrails surround the model:
1. **3-Valued Scoring (`PASS` / `FAIL` / `CANNOT_ASSESS`):** Occluded or blurry regions must never default to a punitive `FAIL`.
2. **Perceptual Hashing (`ImageHash`):** Prevents photo replay fraud across shifts.
3. **Declarative YAML Rubrics (`config/rubric.example.yaml`):** Decouples industry-specific PPE/grooming/kitchen criteria from scoring and calibration infrastructure.
4. **Human-in-the-Loop Calibration (`netra/eval/` + `frontend/`):** Measures cell-by-cell agreement against human QA adjudicators before enabling automated actions.
