# Scripts

Scripts for deployment, verification and teardown of the reference implementation and the cloud site. Every Azure change is represented in tracked templates; scripts orchestrate them and never hold secrets. Each script names its parameters, prerequisites and outputs, gives the same result when it runs again, offers a what-if mode where the change goes through Azure Resource Manager, ends with a non-zero exit code on failure and touches only the resources of its run. Teardown runs after every run, also after a failure. Planned for the implementation phase.

---

Reviewed and curated with the help of AI.
