#let available = json(bytes(sys.inputs.at("font-families", default: "[]")))
#let stack(names) = {
  let selected = names.filter(n => n in available)
  if selected.len() > 0 { selected } else { names }
}
#let serif = stack(("Times New Roman", "Liberation Serif", "Noto Serif CJK SC", "Source Han Serif SC", "Songti SC", "SimSun", "DejaVu Serif"))
#let sans = stack(("Arial", "Segoe UI", "Noto Sans CJK SC", "Source Han Sans SC", "Microsoft YaHei", "SimHei", "DejaVu Sans"))
#let ipa-font = stack(("Charis SIL", "Doulos SIL", "DejaVu Sans", "Segoe UI", "Arial Unicode MS", "Noto Sans"))
#let math-font = stack(("New Computer Modern Math", "Cambria Math", "STIX Two Math")).first()
#let ipa(body) = text(font: ipa-font, body)
#let typography(body) = {
  set text(lang: "zh", region: "cn", font: serif)
  set par(first-line-indent: 0pt, leading: 0.32em, spacing: 0.45em)
  show math.equation: set text(font: math-font)
  body
}
