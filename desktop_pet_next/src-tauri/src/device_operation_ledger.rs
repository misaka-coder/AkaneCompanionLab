//! Receipts live as long as their device epoch can be retried, never FIFO-evicted.
use serde_json::Value;
use std::collections::HashMap;

const LIMIT: usize = 2048;

#[derive(Default)]
pub(crate) struct DeviceOperationLedger {
    epoch: String,
    entries: HashMap<String, (String, Value)>,
}

impl DeviceOperationLedger {
    pub(crate) fn get(&self, key: &str) -> Option<&(String, Value)> {
        self.entries.get(key)
    }

    /// Called under the tool's ledger lock. Recheck the epoch here: a caller
    /// may have waited on that lock across a new Satellite handshake.
    pub(crate) fn reserve(
        &mut self,
        epoch: &str,
        key: String,
        digest: String,
        pending: Value,
    ) -> Result<Option<Value>, &'static str> {
        if !crate::control_lease::epoch_valid(epoch) {
            return Err("device_epoch_expired");
        }
        if self.epoch != epoch {
            // Empty ACTIVE_EPOCH permits local fixtures, but is not proof that
            // another epoch has retired. Never evict a still-valid receipt.
            if !self.epoch.is_empty() && crate::control_lease::epoch_valid(&self.epoch) {
                return Err("device_epoch_mismatch");
            }
            self.entries.clear();
            self.epoch = epoch.to_string();
        }
        if let Some((previous, result)) = self.entries.get(&key) {
            return if previous == &digest {
                Ok(Some(result.clone()))
            } else {
                Err("invocation_id_request_conflict")
            };
        }
        if self.entries.len() >= LIMIT {
            return Err("operation_budget_exhausted");
        }
        self.entries.insert(key, (digest, pending));
        Ok(None)
    }

    pub(crate) fn complete(&mut self, epoch: &str, key: &str, digest: &str, result: Value) {
        // A worker from an expired connection can finish after its entries
        // were retired. It must not resurrect them or overwrite a new epoch.
        if self.epoch == epoch {
            if let Some((previous, receipt)) = self.entries.get_mut(key) {
                if previous == digest {
                    *receipt = result;
                }
            }
        }
    }

    #[cfg(test)]
    pub(crate) fn clear(&mut self) {
        *self = Self::default();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn device_operation_ledger_retains_live_receipts_and_recovers_on_new_epoch() {
        let mut ledger = DeviceOperationLedger::default();
        let old = "ledger-old";
        let new = "ledger-new";
        crate::control_lease::begin_connection(old);
        let pending = json!({"action_state":"unknown","reason":"executing"});
        for i in 0..LIMIT {
            assert_eq!(
                ledger.reserve(old, i.to_string(), "d".into(), pending.clone()),
                Ok(None)
            );
        }
        assert_eq!(
            ledger.reserve(old, "overflow".into(), "d".into(), pending.clone()),
            Err("operation_budget_exhausted")
        );
        assert_eq!(
            ledger.reserve(old, "0".into(), "d".into(), pending.clone()),
            Ok(Some(pending.clone()))
        );
        assert_eq!(
            ledger.reserve(old, "0".into(), "changed".into(), pending.clone()),
            Err("invocation_id_request_conflict")
        );
        let unknown = json!({"action_state":"unknown","reason":"worker_failed"});
        ledger.complete(old, "0", "d", unknown.clone());
        assert_eq!(
            ledger.reserve(old, "0".into(), "d".into(), pending.clone()),
            Ok(Some(unknown))
        );

        crate::control_lease::begin_connection(new);
        assert_eq!(
            ledger.reserve(new, "0".into(), "new".into(), pending.clone()),
            Ok(None)
        );
        assert_eq!(ledger.entries.len(), 1);
        ledger.complete(old, "0", "d", json!({"ok":true}));
        ledger.complete(old, "late-only", "d", json!({"ok":true}));
        assert_eq!(ledger.entries.len(), 1);
        assert_eq!(ledger.get("0").unwrap().1, pending);
        assert_eq!(
            ledger.reserve(old, "1".into(), "d".into(), Value::Null),
            Err("device_epoch_expired")
        );
        assert_eq!(ledger.epoch, new);
        ledger.complete(new, "0", "new", json!({"ok":true}));
        assert_eq!(ledger.get("0").unwrap().1["ok"], true);
    }
}
