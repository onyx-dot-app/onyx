#     @classmethod
#     def from_pretrained(cls, load_directory: str) -> "HybridClassifier":
#         model_path = os.path.join(load_directory, "pytorch_model.bin")
#         config_path = os.path.join(load_directory, "config.json")


#         cls_hidden_states = hidden_states[
#             :, 0, :
#         ]  # Take leap of faith that first token is always [CLS]
#         global_logits = self.connector_global_classifier(cls_hidden_states).view(-1)
#         global_confidence = torch.sigmoid(global_logits).view(-1)


#     @classmethod
#     def from_pretrained(cls, repo_dir: str) -> "ConnectorClassifier":
#         from transformers import DistilBertConfig


