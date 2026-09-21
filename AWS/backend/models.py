"""Model presets for the AWS Bedrock localhost application."""

import os
from typing import Any, Dict, List

from .config import BedrockCredentials, DEFAULT_BEDROCK_MODEL


ModelPreset = Dict[str, Any]

MODEL_PRESETS: Dict[str, ModelPreset] = {
    "Claude Sonnet 4.5 (Bedrock)": {
        "provider": "bedrock",
        "model": DEFAULT_BEDROCK_MODEL,
        "max_tokens": 16000,
        "temperature": 0.2,
    },
}

# The preset whose values pre-fill the Model / Max Tokens / Temperature fields on launch.
DEFAULT_PRESET = "Claude Sonnet 4.5 (Bedrock)"

# Never invent Bedrock IDs: the service rejects identifiers that omit its
# version/date suffix. New Sonnet/Opus releases are added by live discovery;
# optional environment overrides are included only when explicitly configured.
MODEL_OPTIONS = [
    {
        "label": "Claude Sonnet 4.5",
        "id": DEFAULT_BEDROCK_MODEL,
    },
]

for label, variable in (
    ("Claude Sonnet 5", "BEDROCK_SONNET_5_MODEL_ID"),
    ("Claude Fable 5.1", "BEDROCK_FABLE_5_1_MODEL_ID"),
    ("Claude Opus 5", "BEDROCK_OPUS_5_MODEL_ID"),
):
    configured_id = os.getenv(variable, "").strip()
    if configured_id:
        MODEL_OPTIONS.append({"label": label, "id": configured_id})


def discover_model_options(credentials: BedrockCredentials) -> List[ModelPreset]:
    """Return model/profile IDs visible to the supplied AWS keys.

    Discovery is best-effort in the web host. The editable presets remain
    available if the identity lacks Bedrock list permissions.
    """
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "bedrock",
        region_name=credentials.region,
        aws_access_key_id=credentials.access_key,
        aws_secret_access_key=credentials.secret_key,
        config=Config(
            connect_timeout=3,
            read_timeout=10,
            retries={"max_attempts": 2, "mode": "standard"},
        ),
    )
    found = {}

    try:
        response = client.list_foundation_models()
        for summary in response.get("modelSummaries", []):
            model_id = summary.get("modelId")
            inference_types = summary.get("inferenceTypesSupported", [])
            if model_id and "ON_DEMAND" in inference_types:
                found[model_id] = {
                    "label": f"{summary.get('modelName') or model_id} (on-demand)",
                    "id": model_id,
                }
    except Exception:
        pass

    try:
        paginator = client.get_paginator("list_inference_profiles")
        for page in paginator.paginate(typeEquals="SYSTEM_DEFINED"):
            for summary in page.get("inferenceProfileSummaries", []):
                profile_id = summary.get("inferenceProfileId")
                profile_name = summary.get("inferenceProfileName") or profile_id
                model_arns = [item.get("modelArn", "") for item in summary.get("models", [])]
                if profile_id:
                    found[profile_id] = {
                        "label": f"{profile_name} (inference profile)",
                        "id": profile_id,
                        "sourceModelIds": [arn.rsplit("/", 1)[-1] for arn in model_arns],
                    }
    except Exception:
        pass

    return sorted(found.values(), key=lambda item: (item["label"].lower(), item["id"]))


def resolve_inference_profile(credentials: BedrockCredentials, model_id: str) -> str:
    """Resolve a foundation-model ID to a system inference profile when one exists."""
    if model_id.startswith(("global.", "us.", "eu.", "apac.")) or "/inference-profile/" in model_id:
        return model_id

    options = discover_model_options(credentials)
    matches = [
        option["id"]
        for option in options
        if model_id in option.get("sourceModelIds", [])
    ]
    if not matches:
        return model_id
    region_group = credentials.region.split("-", 1)[0] + "."
    return next(
        (item for item in matches if item.startswith("global.")),
        next((item for item in matches if item.startswith(region_group)), matches[0]),
    )
