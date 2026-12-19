#let stimulus-box(label: none, title: none, source: none, style: "boxed", show-line-numbers: false, body) = {
  let tint = if style == "archival" { rgb("#f6f4ef") } else { white }
  let rule = 0.55pt + rgb("#9da5aa")
  let border = if style == "boxed" { rule } else if style in ("archival", "quote") { (left: 2pt + rgb("#71838a")) } else { none }
  block(width: 100%, breakable: true, stroke: border, fill: tint, inset: 7pt)[
    #if label != none or title != none { block(sticky: true, strong((label, title).filter(x => x != none).join(h(4pt)))) }
    #if show-line-numbers { set par.line(numbering: "1"); body } else { body }
    #if source != none { align(right, text(size: 0.87em, source)) }
  ]
}
