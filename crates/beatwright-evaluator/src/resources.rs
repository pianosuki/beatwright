//! Opt-in logical ownership accounting for native registries.
//! Plan wire weight counts only the exact input byte length. Heap use is outside this measure.
use std::sync::{Arc, Mutex};

pub const RESOURCE_DOMAIN_PROFILE_V1: &str = "beatwright.resource_domain_v1";

/// Version 1 logical ceilings. Callers supply every positive field explicitly.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ResourceLimitsV1 {
    pub plans: usize,
    pub selections: usize,
    pub results: usize,
    pub active_calls: usize,
    pub plan_wire_bytes: usize,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct ResourceUseV1 {
    pub plans: usize,
    pub selections: usize,
    pub results: usize,
    pub active_calls: usize,
    pub plan_wire_bytes: usize,
}

/// Each in-use count combines admitted pending work and retained objects.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ResourceSnapshotV1 {
    pub profile: &'static str,
    pub limits: ResourceLimitsV1,
    pub in_use: ResourceUseV1,
}

#[derive(Clone)]
pub struct ResourceDomain(Arc<Inner>);
struct Inner {
    limits: ResourceLimitsV1,
    decode_limits: Option<crate::DecodeLimitsV1>,
    in_use: Mutex<ResourceUseV1>,
    sampler: Option<SamplerBudget>,
    #[cfg(test)]
    last_active_release: Mutex<Option<ResourceUseV1>>,
}

impl ResourceDomain {
    pub(crate) fn same_domain(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.0, &other.0)
    }

    pub fn new(limits: ResourceLimitsV1) -> Result<Self, String> {
        Self::construct(limits, None, None)
    }

    /// Opt into per-operation JSON limits, shared by all participating owners.
    pub fn with_decode_limits(
        limits: ResourceLimitsV1,
        decode: crate::DecodeLimitsV1,
    ) -> Result<Self, String> {
        decode.validate()?;
        Self::construct(limits, Some(decode), None)
    }

    /// Opt into experimental aggregate raster storage and concurrent work limits.
    pub fn with_sampler_limits(
        limits: ResourceLimitsV1,
        sampler: SamplerLimits,
    ) -> Result<Self, String> {
        if sampler.bytes == 0 || sampler.work == 0 {
            return Err("sampler limits must be positive".into());
        }
        Self::construct(limits, None, Some(sampler))
    }

    /// Enable JSON admission and experimental raster accounting.
    pub fn with_decode_and_sampler_limits(
        limits: ResourceLimitsV1,
        decode: crate::DecodeLimitsV1,
        sampler: SamplerLimits,
    ) -> Result<Self, String> {
        decode.validate()?;
        if sampler.bytes == 0 || sampler.work == 0 {
            return Err("sampler limits must be positive".into());
        }
        Self::construct(limits, Some(decode), Some(sampler))
    }

    pub fn sampler_snapshot(&self) -> Option<SamplerUse> {
        self.0.sampler.as_ref().map(|s| *s.in_use.lock().unwrap())
    }

    #[cfg(test)]
    pub(crate) fn reset_sampler_peak(&self) {
        let budget = self.0.sampler.as_ref().unwrap();
        let used = budget.in_use.lock().unwrap();
        *budget.peak.lock().unwrap() = *used;
    }
    #[cfg(test)]
    pub(crate) fn sampler_peak(&self) -> SamplerUse {
        *self.0.sampler.as_ref().unwrap().peak.lock().unwrap()
    }

    pub(crate) fn reserve_sampler(&self, amount: SamplerUse) -> Result<SamplerLease, String> {
        let budget = self
            .0
            .sampler
            .as_ref()
            .ok_or("sampler resource limits not configured")?;
        let mut used = budget.in_use.lock().unwrap();
        let bytes = used
            .bytes
            .checked_add(amount.bytes)
            .filter(|v| *v <= budget.limits.bytes)
            .ok_or("sampler resource domain limit: bytes")?;
        let work = used
            .work
            .checked_add(amount.work)
            .filter(|v| *v <= budget.limits.work)
            .ok_or("sampler resource domain limit: work")?;
        *used = SamplerUse { bytes, work };
        #[cfg(test)]
        {
            let mut peak = budget.peak.lock().unwrap();
            peak.bytes = peak.bytes.max(bytes);
            peak.work = peak.work.max(work);
        }
        Ok(SamplerLease {
            domain: self.clone(),
            amount,
        })
    }

    pub fn decode_limits(&self) -> Option<crate::DecodeLimitsV1> {
        self.0.decode_limits
    }

    fn construct(
        limits: ResourceLimitsV1,
        decode_limits: Option<crate::DecodeLimitsV1>,
        sampler_limits: Option<SamplerLimits>,
    ) -> Result<Self, String> {
        for (name, value) in limits.fields() {
            if value == 0 {
                return Err(format!("resource limit {name} must be positive"));
            }
        }
        Ok(Self(Arc::new(Inner {
            limits,
            decode_limits,
            in_use: Mutex::new(ResourceUseV1::default()),
            sampler: sampler_limits.map(|limits| SamplerBudget {
                limits,
                in_use: Mutex::new(SamplerUse::default()),
                #[cfg(test)]
                peak: Mutex::new(SamplerUse::default()),
            }),
            #[cfg(test)]
            last_active_release: Mutex::new(None),
        })))
    }

    pub fn snapshot(&self) -> ResourceSnapshotV1 {
        ResourceSnapshotV1 {
            profile: RESOURCE_DOMAIN_PROFILE_V1,
            limits: self.0.limits,
            in_use: *self.0.in_use.lock().unwrap(),
        }
    }

    pub(crate) fn reserve(
        &self,
        retained: ResourceUseV1,
        active: ResourceUseV1,
    ) -> Result<(Lease, Lease), String> {
        let mut usage = self.0.in_use.lock().unwrap();
        let current = usage.fields();
        let retain = retained.fields();
        let call = active.fields();
        let limits = self.0.limits.fields();
        let mut next = [0; 5];
        for i in 0..5 {
            next[i] = current[i]
                .1
                .checked_add(retain[i].1)
                .and_then(|value| value.checked_add(call[i].1))
                .filter(|value| *value <= limits[i].1)
                .ok_or_else(|| format!("resource domain limit: {}", current[i].0))?;
        }
        *usage = ResourceUseV1::from_values(next);
        Ok((
            Lease {
                domain: self.clone(),
                amount: retained,
            },
            Lease {
                domain: self.clone(),
                amount: active,
            },
        ))
    }

    #[cfg(test)]
    pub(crate) fn last_active_release(&self) -> Option<ResourceUseV1> {
        *self.0.last_active_release.lock().unwrap()
    }
}

/// Limits on live bytes and concurrent work units for the private sampler.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SamplerLimits {
    pub bytes: u64,
    pub work: u64,
}
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct SamplerUse {
    pub bytes: u64,
    pub work: u64,
}
struct SamplerBudget {
    limits: SamplerLimits,
    in_use: Mutex<SamplerUse>,
    #[cfg(test)]
    peak: Mutex<SamplerUse>,
}
pub(crate) struct SamplerLease {
    domain: ResourceDomain,
    amount: SamplerUse,
}
impl SamplerLease {
    pub(crate) fn belongs_to(&self, domain: &ResourceDomain) -> bool {
        Arc::ptr_eq(&self.domain.0, &domain.0)
    }
}
impl Drop for SamplerLease {
    fn drop(&mut self) {
        let budget = self.domain.0.sampler.as_ref().expect("sampler budget");
        let mut used = budget.in_use.lock().unwrap();
        used.bytes = used
            .bytes
            .checked_sub(self.amount.bytes)
            .expect("sampler byte lease underflow");
        used.work = used
            .work
            .checked_sub(self.amount.work)
            .expect("sampler work lease underflow");
    }
}

impl ResourceLimitsV1 {
    fn fields(self) -> [(&'static str, usize); 5] {
        [
            ("plans", self.plans),
            ("selections", self.selections),
            ("results", self.results),
            ("active_calls", self.active_calls),
            ("plan_wire_bytes", self.plan_wire_bytes),
        ]
    }
}
impl ResourceUseV1 {
    fn fields(self) -> [(&'static str, usize); 5] {
        [
            ("plans", self.plans),
            ("selections", self.selections),
            ("results", self.results),
            ("active_calls", self.active_calls),
            ("plan_wire_bytes", self.plan_wire_bytes),
        ]
    }
    fn from_values(x: [usize; 5]) -> Self {
        Self {
            plans: x[0],
            selections: x[1],
            results: x[2],
            active_calls: x[3],
            plan_wire_bytes: x[4],
        }
    }
}

pub(crate) struct Lease {
    domain: ResourceDomain,
    amount: ResourceUseV1,
}
impl Drop for Lease {
    fn drop(&mut self) {
        let mut usage = self.domain.0.in_use.lock().unwrap();
        #[cfg(test)]
        if self.amount.active_calls != 0 {
            *self.domain.0.last_active_release.lock().unwrap() = Some(*usage);
        }
        let old = usage.fields();
        let amount = self.amount.fields();
        let mut next = [0; 5];
        for i in 0..5 {
            next[i] = old[i]
                .1
                .checked_sub(amount[i].1)
                .expect("resource lease underflow");
        }
        *usage = ResourceUseV1::from_values(next);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checked_vector_admission_never_partially_mutates() {
        let domain = ResourceDomain::new(ResourceLimitsV1 {
            plans: usize::MAX,
            selections: 1,
            results: 1,
            active_calls: 1,
            plan_wire_bytes: usize::MAX,
        })
        .unwrap();
        let retained = ResourceUseV1 {
            plans: usize::MAX,
            plan_wire_bytes: usize::MAX,
            ..Default::default()
        };
        let (lease, active) = domain.reserve(retained, ResourceUseV1::default()).unwrap();
        assert_eq!(
            domain
                .reserve(
                    ResourceUseV1 {
                        plans: 1,
                        ..Default::default()
                    },
                    ResourceUseV1::default()
                )
                .err()
                .as_deref(),
            Some("resource domain limit: plans")
        );
        assert_eq!(domain.snapshot().in_use, retained);
        drop(active);
        drop(lease);
        assert_eq!(domain.snapshot().in_use, ResourceUseV1::default());
    }

    #[test]
    fn later_dimension_refusal_keeps_earlier_dimensions_unchanged() {
        let limits = ResourceLimitsV1 {
            plans: 2,
            selections: 2,
            results: 2,
            active_calls: 2,
            plan_wire_bytes: 8,
        };
        let domain = ResourceDomain::new(limits).unwrap();
        let (held, call) = domain
            .reserve(
                ResourceUseV1 {
                    plans: 1,
                    plan_wire_bytes: 8,
                    ..Default::default()
                },
                ResourceUseV1::default(),
            )
            .unwrap();
        drop(call);
        assert_eq!(
            domain
                .reserve(
                    ResourceUseV1 {
                        plans: 1,
                        plan_wire_bytes: 1,
                        ..Default::default()
                    },
                    ResourceUseV1 {
                        active_calls: 1,
                        ..Default::default()
                    }
                )
                .err()
                .as_deref(),
            Some("resource domain limit: plan_wire_bytes")
        );
        assert_eq!(
            domain.snapshot(),
            ResourceSnapshotV1 {
                profile: RESOURCE_DOMAIN_PROFILE_V1,
                limits,
                in_use: ResourceUseV1 {
                    plans: 1,
                    plan_wire_bytes: 8,
                    ..Default::default()
                }
            }
        );
        drop(held);
    }
    fn sampler_domain(bytes: u64, work: u64) -> ResourceDomain {
        ResourceDomain::with_sampler_limits(
            ResourceLimitsV1 {
                plans: 1,
                selections: 1,
                results: 1,
                active_calls: 1,
                plan_wire_bytes: 1,
            },
            SamplerLimits { bytes, work },
        )
        .unwrap()
    }

    #[test]
    fn sampler_overflow_and_later_dimension_failure_are_atomic() {
        let domain = sampler_domain(u64::MAX, u64::MAX);
        let held = domain
            .reserve_sampler(SamplerUse {
                bytes: u64::MAX,
                work: 1,
            })
            .unwrap();
        assert!(domain
            .reserve_sampler(SamplerUse { bytes: 1, work: 1 })
            .is_err());
        assert_eq!(
            domain.sampler_snapshot(),
            Some(SamplerUse {
                bytes: u64::MAX,
                work: 1
            })
        );
        drop(held);
        let held = domain
            .reserve_sampler(SamplerUse {
                bytes: 1,
                work: u64::MAX,
            })
            .unwrap();
        assert!(domain
            .reserve_sampler(SamplerUse { bytes: 1, work: 1 })
            .is_err());
        assert_eq!(
            domain.sampler_snapshot(),
            Some(SamplerUse {
                bytes: 1,
                work: u64::MAX
            })
        );
        drop(held);
        assert_eq!(domain.sampler_snapshot(), Some(SamplerUse::default()));
    }

    #[test]
    fn simultaneous_sampler_callers_contend_for_one_budget() {
        use std::sync::{Arc, Barrier};
        for amounts in [
            [
                SamplerUse { bytes: 6, work: 1 },
                SamplerUse { bytes: 1, work: 6 },
            ],
            [
                SamplerUse { bytes: 4, work: 4 },
                SamplerUse { bytes: 4, work: 4 },
            ],
        ] {
            let domain = sampler_domain(6, 6);
            let barrier = Arc::new(Barrier::new(2));
            let threads: Vec<_> = amounts
                .into_iter()
                .map(|amount| {
                    let domain = domain.clone();
                    let barrier = barrier.clone();
                    std::thread::spawn(move || {
                        barrier.wait();
                        let lease = domain.reserve_sampler(amount);
                        barrier.wait(); // Keep any successful reservation live through both attempts.
                        lease.is_ok()
                    })
                })
                .collect();
            assert_eq!(
                threads
                    .into_iter()
                    .map(|t| t.join().unwrap())
                    .filter(|ok| *ok)
                    .count(),
                1
            );
            assert_eq!(domain.sampler_snapshot(), Some(SamplerUse::default()));
        }
    }
}
