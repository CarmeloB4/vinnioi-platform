"""Dispatcher Actions con argomenti strutturati; mai eseguire shell da input workflow."""

import os
import subprocess
from pathlib import Path

operation = os.environ["OPERATION"]
run_id = "github-" + os.environ["GITHUB_RUN_ID"]
command = ["vinnioi-ops", operation]
if operation == "run":
    # Il ciclo automatico esegue più canali nello stesso run di Actions: id distinto per canale.
    channel = os.environ["CHANNEL"]
    command += ["--channel", channel, "--run-id", f"{run_id}-{channel}"]
    if os.environ.get("INITIALIZE") == "true":
        command += ["--initialize"]
elif operation == "backup":
    command += ["--run-id", run_id]
elif operation == "prepare-publication":
    command += ["--output", str(Path(os.environ["RUNNER_TEMP"]) / "candidate")]
elif operation == "publish":
    review = Path(os.environ["RUNNER_TEMP"]) / "review.json"
    review.write_text(os.environ["REVIEW"])
    command += ["--candidate-sha256", os.environ["CANDIDATE"], "--review", str(review)]
elif operation == "run-context":
    # Unico input remoto ammesso: l'URL del comunicato, verificato dall'allowlist del canale.
    command += ["--reservoir-page", os.environ["RESERVOIR_PAGE"], "--run-id", run_id]
    if os.environ.get("INITIALIZE") == "true":
        command += ["--initialize"]
elif operation == "auto-publish":
    pass  # Nessun argomento: candidato, controlli e firma avvengono nello stesso comando.
elif operation == "auto-publish-context":
    if os.environ.get("WITHOUT_INDICATORS") == "true":
        command += ["--without-indicators"]
elif operation == "prepare-context-publication":
    command += ["--output", str(Path(os.environ["RUNNER_TEMP"]) / "context-candidate")]
    if os.environ.get("WITHOUT_INDICATORS") == "true":
        command += ["--without-indicators"]
elif operation == "publish-context":
    review = Path(os.environ["RUNNER_TEMP"]) / "review.json"
    review.write_text(os.environ["REVIEW"])
    command += ["--candidate-sha256", os.environ["CANDIDATE"], "--review", str(review)]
elif operation != "integrity":
    raise ValueError("Operazione non qualificata")
subprocess.run(command, check=True)
