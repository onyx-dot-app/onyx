# from model_server.constants import MODEL_WARM_UP_STRING
# from model_server.legacy.onyx_torch_model import ConnectorClassifier
# from model_server.legacy.onyx_torch_model import HybridClassifier
# from model_server.utils import simple_log_function_time
# from onyx.utils.logger import setup_logger
# from shared_configs.configs import CONNECTOR_CLASSIFIER_MODEL_REPO
# from shared_configs.configs import CONNECTOR_CLASSIFIER_MODEL_TAG
# from shared_configs.configs import INDEXING_ONLY
# from shared_configs.configs import INTENT_MODEL_TAG
# from shared_configs.configs import INTENT_MODEL_VERSION
# from shared_configs.model_server_models import IntentRequest
# from shared_configs.model_server_models import IntentResponse


# _INFORMATION_CONTENT_MODEL_PROMPT_PREFIX: str = ""  # spec to model version!


#     if _CONNECTOR_CLASSIFIER_TOKENIZER is None:
#         # The tokenizer details are not uploaded to the HF hub since it's just the
#         # unmodified distilbert tokenizer.
#         _CONNECTOR_CLASSIFIER_TOKENIZER = cast(
#             PreTrainedTokenizer,
#             AutoTokenizer.from_pretrained("distilbert-base-uncased"),
#         )
#     return _CONNECTOR_CLASSIFIER_TOKENIZER


# def get_local_connector_classifier(
#     model_name_or_path: str = CONNECTOR_CLASSIFIER_MODEL_REPO,
#     tag: str = CONNECTOR_CLASSIFIER_MODEL_TAG,
# ) -> ConnectorClassifier:
#     global _CONNECTOR_CLASSIFIER_MODEL
#     if _CONNECTOR_CLASSIFIER_MODEL is None:
#         try:
#             # Calculate where the cache should be, then load from local if available
#             local_path = snapshot_download(
#                 repo_id=model_name_or_path, revision=tag, local_files_only=True
#             )
#             _CONNECTOR_CLASSIFIER_MODEL = ConnectorClassifier.from_pretrained(
#                 local_path
#             )
#         except Exception as e:
#             logger.warning(f"Failed to load model directly: {e}")
#             try:
#                 # Attempt to download the model snapshot
#                 logger.info(f"Downloading model snapshot for {model_name_or_path}")
#                 local_path = snapshot_download(repo_id=model_name_or_path, revision=tag)
#                 _CONNECTOR_CLASSIFIER_MODEL = ConnectorClassifier.from_pretrained(
#                     local_path
#                 )
#             except Exception as e:
#                 logger.error(
#                     f"Failed to load model even after attempted snapshot download: {e}"
#                 )
#                 raise
#     return _CONNECTOR_CLASSIFIER_MODEL


#     global _INTENT_TOKENIZER
#     if _INTENT_TOKENIZER is None:
#         # The tokenizer details are not uploaded to the HF hub since it's just the
#         # unmodified distilbert tokenizer.
#         _INTENT_TOKENIZER = cast(
#             PreTrainedTokenizer,
#             AutoTokenizer.from_pretrained("distilbert-base-uncased"),
#         )
#     return _INTENT_TOKENIZER


# def get_local_intent_model(
#     model_name_or_path: str = INTENT_MODEL_VERSION,
#     tag: str | None = INTENT_MODEL_TAG,
# ) -> HybridClassifier:
#     global _INTENT_MODEL
#     if _INTENT_MODEL is None:
#         try:
#             # Calculate where the cache should be, then load from local if available
#             logger.notice(f"Loading model from local cache: {model_name_or_path}")
#             local_path = snapshot_download(
#                 repo_id=model_name_or_path, revision=tag, local_files_only=True
#             )
#             _INTENT_MODEL = HybridClassifier.from_pretrained(local_path)
#             logger.notice(f"Loaded model from local cache: {local_path}")
#         except Exception as e:
#             logger.warning(f"Failed to load model directly: {e}")
#             try:
#                 # Attempt to download the model snapshot
#                 logger.notice(f"Downloading model snapshot for {model_name_or_path}")
#                 local_path = snapshot_download(
#                     repo_id=model_name_or_path, revision=tag, local_files_only=False
#                 )
#                 _INTENT_MODEL = HybridClassifier.from_pretrained(local_path)
#             except Exception as e:
#                 logger.error(
#                     f"Failed to load model even after attempted snapshot download: {e}"
#                 )
#                 raise
#     return _INTENT_MODEL


#     global _INFORMATION_CONTENT_MODEL
#     if _INFORMATION_CONTENT_MODEL is None:
#         try:
#             # Calculate where the cache should be, then load from local if available
#             logger.notice(
#                 f"Loading content information model from local cache: {model_name_or_path}"
#             )
#             local_path = snapshot_download(
#                 repo_id=model_name_or_path, revision=tag, local_files_only=True
#             )
#             _INFORMATION_CONTENT_MODEL = SetFitModel.from_pretrained(local_path)
#             logger.notice(
#                 f"Loaded content information model from local cache: {local_path}"
#             )
#         except Exception as e:
#             logger.warning(f"Failed to load content information model directly: {e}")
#             try:
#                 # Attempt to download the model snapshot
#                 logger.notice(
#                     f"Downloading content information model snapshot for {model_name_or_path}"
#                 )
#                 local_path = snapshot_download(
#                     repo_id=model_name_or_path, revision=tag, local_files_only=False
#                 )
#                 _INFORMATION_CONTENT_MODEL = SetFitModel.from_pretrained(local_path)
#             except Exception as e:
#                 logger.error(
#                     f"Failed to load content information model even after attempted snapshot download: {e}"
#                 )
#                 raise


# @simple_log_function_time()
# def run_inference(tokens: "BatchEncoding") -> tuple[list[float], list[float]]:
#     intent_model = get_local_intent_model()
#     device = intent_model.device


#     # Move tensors to CPU before applying softmax and converting to numpy
#     intent_probabilities = F.softmax(intent_logits.cpu(), dim=-1).numpy()[0]
#     token_probabilities = F.softmax(token_logits.cpu(), dim=-1).numpy()[0]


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


#         # Pre-process batch to handle long input exceptions
#         for j, text in enumerate(batch):
#             if len(text) == 0:
#                 # if no input, treat as non-informative from the model's perspective
#                 batch_output_classes[j] = np.array(0)
#                 batch_probabilities[j] = np.array(0.0)
#                 logger.warning("Input for Content Information Model is empty")

#             elif (
#                 len(text.split())
#                 <= INDEXING_INFORMATION_CONTENT_CLASSIFICATION_CUTOFF_LENGTH
#             ):
#                 # if input is short, use the model
#                 batch_with_prefix.append(
#                     _INFORMATION_CONTENT_MODEL_PROMPT_PREFIX + text
#                 )
#                 batch_indices.append(j)
#             else:
#                 # if longer than cutoff, treat as informative (stay with default), but issue warning
#                 logger.warning("Input for Content Information Model too long")

#         if batch_with_prefix:  # Only run model if we have valid inputs
#             # Get predictions for the batch
#             model_output_classes = content_model(batch_with_prefix)
#             model_output_probabilities = content_model.predict_proba(batch_with_prefix)


#     if not len(tokens) == len(is_keyword):
#         raise ValueError("Length of tokens and keyword predictions must match")


#     if len(model_input.input_ids[0]) > 512:
#         # If the user text is too long, assume it is semantic and keep all words
#         return True, intent_req.query.split()


#     try:
#         keywords = map_keywords(model_input.input_ids[0], tokenizer, keyword_preds)
#     except Exception as e:
#         logger.warning(
#             f"Failed to extract keywords for query: {intent_req.query} due to {e}"
#         )
#         # Fallback to keeping all words
#         keywords = intent_req.query.split()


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
