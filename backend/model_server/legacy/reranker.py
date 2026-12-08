# @simple_log_function_time()
# async def local_rerank(query: str, docs: list[str], model_name: str) -> list[float]:
#     cross_encoder = get_local_reranking_model(model_name)
#     # Run CPU-bound reranking in a thread pool
#     return await asyncio.get_event_loop().run_in_executor(
#         None,
#         lambda: cross_encoder.predict([(query, doc) for doc in docs]).tolist(),
#     )


# @router.post("/cross-encoder-scores")
# async def process_rerank_request(rerank_request: RerankRequest) -> RerankResponse:
#     """Cross encoders can be purely black box from the app perspective"""
#     # Only local models should use this endpoint - API providers should make direct API calls
#     if rerank_request.provider_type is not None:
#         raise ValueError(
#             f"Model server reranking endpoint should only be used for local models. "
#             f"API provider '{rerank_request.provider_type}' should make direct API calls instead."
#         )


#     if not rerank_request.documents or not rerank_request.query:
#         raise HTTPException(
#             status_code=400, detail="Missing documents or query for reranking"
#         )
#     if not all(rerank_request.documents):
#         raise ValueError("Empty documents cannot be reranked.")

#     try:
#         # At this point, provider_type is None, so handle local reranking
#         sim_scores = await local_rerank(
#             query=rerank_request.query,
#             docs=rerank_request.documents,
#             model_name=rerank_request.model_name,
#         )
#         return RerankResponse(scores=sim_scores)

