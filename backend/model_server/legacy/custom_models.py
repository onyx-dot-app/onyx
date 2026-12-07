# @simple_log_function_time()
# def run_inference(tokens: "BatchEncoding") -> tuple[list[float], list[float]]:
#     intent_model = get_local_intent_model()
#     device = intent_model.device


# @simple_log_function_time()
# def run_content_classification_inference(
#     text_inputs: list[str],
# ) -> list[ContentClassificationPrediction]:
#     """
#     Assign a score to the segments in question. The model stored in get_local_information_content_model()
#     creates the 'model score' based on its training, and the scores are then converted to a 0.0-1.0 scale.
#     In the code outside of the model/inference model servers that score will be converted into the actual
#     boost factor.
#     """


#     if not len(tokens) == len(is_keyword):
#         raise ValueError("Length of tokens and keyword predictions must match")


# @router.post("/connector-classification")
# async def process_connector_classification_request(
#     classification_request: ConnectorClassificationRequest,
# ) -> ConnectorClassificationResponse:
#     if INDEXING_ONLY:
#         raise RuntimeError(
#             "Indexing model server should not call connector classification endpoint"
#         )


# @router.post("/query-analysis")
# async def process_analysis_request(
#     intent_request: IntentRequest,
# ) -> IntentResponse:
#     if INDEXING_ONLY:
#         raise RuntimeError("Indexing model server should not call intent endpoint")


# @router.post("/content-classification")
# async def process_content_classification_request(
#     content_classification_requests: list[str],
# ) -> list[ContentClassificationPrediction]:
#     return run_content_classification_inference(content_classification_requests)
