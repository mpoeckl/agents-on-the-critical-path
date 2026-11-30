# ADR-0010: One SQL engine family in both zones

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P10, P12 |

## Context

The solution needs transactional operational data, retrieval over approved documents (vector and full-text search with access filters) and a tamper-evident decision log. A state change and its log entry should commit in one local transaction. The local zone runs on Azure Local, where many cloud data services are not available.

## Decision

- **Local zone:** SQL Server 2025 on Azure Local, enabled by Azure Arc for inventory, patching and security, holds the operational store, the retrieval index and the decision log. The operational store and the decision log are separate schemas of one database, so that a state change and its audit record commit together.
- **Cloud zone:** Azure SQL Database holds the exchange store with its outbox.
- Retrieval uses the vector data type with exact search after attribute filtering, combined with full-text search. The approximate vector index is not required at the expected index sizes; in SQL Server 2025 it is a preview feature.
- The decision log uses ledger tables, which SQL Server 2022 and later and Azure SQL Database support.

## Consequences

- One engine, one skill set and one set of tools for data, retrieval and audit.
- Local availability (availability groups across data centres) and backups are the operator's responsibility; native database backups keep working without Azure connectivity.
- Very large retrieval corpora may later need the approximate vector index or a dedicated search service.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Azure AI Search for retrieval | Not available on Azure Local |
| A separate vector database | A second engine to operate, secure and back up |
| SQL Managed Instance enabled by Azure Arc in the local zone | A valid option on AKS enabled by Azure Arc; evaluate its feature set (ledger, vector, full-text) against the requirements before selecting it |
| A document or key-value store | No ledger tables and no single transaction with the relational state |

---

Reviewed and curated with the help of AI.
