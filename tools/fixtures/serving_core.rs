//! Disposable signer and verifier for the offline Core/Refinery experiment only.
//! The published fixture seed has no authority outside these temporary stores.
use anyhow::{ensure, Result};
use ring::signature::{Ed25519KeyPair, KeyPair};
use runspindle_core::{
    candidate_approval::{
        ApprovalRecord, ApprovalRequest, ApprovalStore, Approver, BudgetReceipt, CostReceipt,
        EvaluationReceipt, SafetyReceipt, TrustStore, VERSION,
    },
    durable::{self, ArtifactRef, Store},
    runtime::Binding,
};
use serde::Deserialize;
use std::io::{self, Read};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Evidence {
    generation: u64,
    activation: String,
    candidate: String,
    baseline: String,
    dataset: String,
    split: String,
    report: String,
    policy: String,
    predecessor: Option<ArtifactRef>,
    passed: bool,
    safe: bool,
    heldout: u64,
    attempts: u64,
}

fn grant(request: &ApprovalRequest, signer: &Ed25519KeyPair) -> Approver {
    Approver {
        issuer: request.approver_issuer.clone(),
        key_id: request.approver_key_id.clone(),
        role: "candidate_approver".into(),
        namespace: request.namespace.clone(),
        generation: request.generation,
        candidate_sha256: request.candidate.sha256.clone(),
        policy_revision: request.policy_revision.clone(),
        max_spend_microusd: 0,
        max_provider_calls: 8,
        trust_epoch: 1,
        not_before_ms: 100,
        expires_at_ms: 10_000,
        public_key: signer.public_key().as_ref().to_vec(),
        revoked: false,
    }
}

fn issue(input: Evidence, store: &mut Store) -> Result<ApprovalRequest> {
    let (action, output) = match input.generation {
        0 => ("install", "copper"),
        1 => ("replace", "jade"),
        2 => ("restore", "copper"),
        _ => anyhow::bail!("not a fixture generation"),
    };
    ensure!(input.activation == action && input.baseline == "baseline");
    ensure!(
        input.candidate
            == format!(r#"{{"format":"synthetic.map.v1","responses":{{"hello":"{output}"}}}}"#)
    );
    ensure!(input.heldout == 2 && input.attempts == 4);
    let policy = durable::digest(input.policy.as_bytes());
    let binding = Binding {
        task_id: "offline-serving".into(),
        revision: 1,
        operation_id: "joint-fixture".into(),
        policy_revision: policy.clone(),
        host_id: "local".into(),
        workspace_id: "disposable".into(),
        lease_epoch: 1,
    };
    let mut put = |kind: &str, content: &[u8]| {
        let name = format!("{}-{}", kind, durable::digest(content));
        store.put(durable::VERSION, binding.clone(), name, 1, content)
    };
    let candidate = put("candidate", input.candidate.as_bytes())?;
    let baseline = put("baseline", input.baseline.as_bytes())?;
    let dataset_manifest = put("dataset", input.dataset.as_bytes())?;
    let heldout_split = put("split", input.split.as_bytes())?;
    let report = put("report", input.report.as_bytes())?;
    let evaluation = put(
        "evaluation",
        &serde_json::to_vec(&EvaluationReceipt {
            version: VERSION.into(),
            candidate_sha256: candidate.sha256.clone(),
            baseline_sha256: baseline.sha256.clone(),
            dataset_manifest_sha256: dataset_manifest.sha256.clone(),
            heldout_split_sha256: heldout_split.sha256.clone(),
            policy_revision: policy.clone(),
            heldout_passed: input.passed,
            heldout_cases: input.heldout,
        })?,
    )?;
    let safety = put(
        "safety",
        &serde_json::to_vec(&SafetyReceipt {
            version: VERSION.into(),
            evaluation_sha256: evaluation.sha256.clone(),
            policy_revision: policy.clone(),
            passed: input.safe,
        })?,
    )?;
    let cost = put(
        "cost",
        &serde_json::to_vec(&CostReceipt {
            version: VERSION.into(),
            evaluation_sha256: evaluation.sha256.clone(),
            // Only scripted attempts. Refinery's synthetic units have no USD value.
            spend_microusd: 0,
            provider_calls: input.attempts,
        })?,
    )?;
    let budget = put(
        "budget",
        &serde_json::to_vec(&BudgetReceipt {
            version: VERSION.into(),
            max_spend_microusd: 0,
            max_provider_calls: 8,
        })?,
    )?;
    Ok(ApprovalRequest {
        version: VERSION.into(),
        namespace: "local".into(),
        generation: input.generation,
        request_id: format!("{}:{}", input.activation, report.sha256),
        approver_issuer: "fictional-reviewer".into(),
        approver_key_id: "fixture-only".into(),
        candidate,
        baseline,
        dataset_manifest,
        heldout_split,
        evaluation,
        safety,
        cost,
        budget,
        predecessor: input.predecessor,
        policy_revision: policy,
        not_before_ms: 100,
        expires_at_ms: 10_000,
    })
}

fn run() -> Result<()> {
    ensure!(std::fs::read(".fixture")? == b"disposable-core-serving-v1");
    let action = std::env::args().nth(1).unwrap_or_default();
    let mut input = Vec::new();
    io::stdin().take(262145).read_to_end(&mut input)?;
    ensure!(input.len() <= 262144);
    let mut artifacts = Store::open("artifacts.sqlite")?;
    let mut approvals = ApprovalStore::open("approvals.sqlite")?;
    let mut trust = TrustStore::open("trust.sqlite")?;
    let signer = Ed25519KeyPair::from_seed_unchecked(&[0x46; 32])
        .map_err(|_| anyhow::anyhow!("fixture signer"))?;
    let (request, signature, expected) = if action == "issue" {
        let request = issue(serde_json::from_slice(&input)?, &mut artifacts)?;
        trust.grant(&grant(&request, &signer))?;
        let signature = signer
            .sign(&request.signing_bytes()?)
            .as_ref()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>();
        (request, signature, None)
    } else {
        let record: ApprovalRecord = serde_json::from_slice(&input)?;
        ensure!(
            record.request.namespace == "local"
                && record.request.approver_issuer == "fictional-reviewer"
        );
        if action == "revoke" {
            trust.revoke(&grant(&record.request, &signer))?;
            println!("true");
            return Ok(());
        }
        ensure!(action == "verify" || action == "expired");
        (
            record.request.clone(),
            record.signature_hex.clone(),
            Some(record),
        )
    };
    let now = if action == "expired" { 10_000 } else { 1_000 };
    let retained = approvals.approve(&artifacts, &request, &signature, &trust.source(), now)?;
    if let Some(record) = expected {
        ensure!(record == retained);
    }
    println!("{}", serde_json::to_string(&retained)?);
    Ok(())
}

fn main() {
    if run().is_err() {
        eprintln!("fixture authority denied");
        std::process::exit(78);
    }
}
