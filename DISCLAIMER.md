# Provenance and Attribution

This repository re-implements, from scratch and against public documentation
and publicly observable behavior, several patterns pioneered by Fortémi
(github.com/Fortemi/fortemi, Business Source License 1.1):

- The pipeline service (services/pipeline): the staged job cascade
  (doc_type, metadata, title, concepts, references, related_concepts,
  revise, embed, linking), the lease-based claim over Elasticsearch with
  optimistic concurrency, and the retry/backoff policies follow the
  architecture documented in Fortémi v2026.7.1 and measured on a real
  installation of it.
- The GLiNER server (services/gliner-server): its HTTP contract replicates
  the protocol of Fortémi's public client (crates/matric-inference/src/
  gliner.rs) for behavioral compatibility. The model itself is urchade/GLiNER
  (Apache-2.0).

No source code was copied from Fortémi. All code in this repository is an
original clean-room implementation, licensed AGPL-3.0 as the rest of this
repository. This project is an independent implementation: it is not
affiliated with or endorsed by Fortémi's author.