//! Per-operation logical JSON admission, separate from retained heap accounting.
use std::cell::Cell;

pub const DECODE_PROFILE_V1: &str = "beatwright.decode_v1";

/// Counts values (containers included) and UTF-8 bytes in decoded strings/keys.
/// A plan load shares these limits across its envelope and embedded author JSON.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DecodeLimitsV1 {
    pub values: usize,
    pub text_bytes: usize,
}

impl DecodeLimitsV1 {
    pub(crate) fn validate(self) -> Result<(), String> {
        for (name, value) in [("values", self.values), ("text_bytes", self.text_bytes)] {
            if value == 0 {
                return Err(format!("decode limit {name} must be positive"));
            }
        }
        Ok(())
    }
}

pub(crate) struct DecodeBudget {
    limits: DecodeLimitsV1,
    values: Cell<usize>,
    text_bytes: Cell<usize>,
}

impl DecodeBudget {
    pub(crate) fn new(limits: DecodeLimitsV1) -> Self {
        Self {
            limits,
            values: Cell::new(0),
            text_bytes: Cell::new(0),
        }
    }

    pub(crate) fn value(&self) -> Result<(), &'static str> {
        Self::charge(
            &self.values,
            1,
            self.limits.values,
            "resource_limit: decoded values",
        )
    }

    pub(crate) fn text(&self, bytes: usize) -> Result<(), &'static str> {
        Self::charge(
            &self.text_bytes,
            bytes,
            self.limits.text_bytes,
            "resource_limit: decoded text bytes",
        )
    }

    fn charge(
        counter: &Cell<usize>,
        amount: usize,
        limit: usize,
        error: &'static str,
    ) -> Result<(), &'static str> {
        let next = counter
            .get()
            .checked_add(amount)
            .filter(|x| *x <= limit)
            .ok_or(error)?;
        counter.set(next);
        Ok(())
    }
}
