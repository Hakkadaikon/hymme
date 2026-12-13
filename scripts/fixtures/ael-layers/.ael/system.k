import ael
import ael.impl
import ael.ref

ael.Component("domain") {
    title = "domain"
    statement = "Business rules, free of I/O."
    forbids = [
        ael.Forbid(ref.component("infra")) { per = [ref.decision("layers")] }
    ]
}
impl.Bind(ref.component("domain")) { owns = [impl.glob("src/domain/**")] }

ael.Component("infra") {
    title = "infra"
    statement = "Storage behind the domain's ports."
}
impl.Bind(ref.component("infra")) { owns = [impl.glob("src/infra/**")] }

ael.Decision("layers") {
    title = "Domain does not reach infrastructure"
    statement = "domain never imports infra."
    rationale = "Keep the rules testable without storage."
    rejected_alternatives = { "domain_imports_infra": "Rules would need real storage in every test." }
    governs = [ref.component("domain"), ref.component("infra")]
}
