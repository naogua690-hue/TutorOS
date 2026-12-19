#let badge(label, error: false) = box(radius: 2pt, inset: (x: 4pt, y: 2pt),
  fill: if error { rgb("#f7e8e7") } else { rgb("#e9eff2") },
  text(size: 0.84em, fill: if error { rgb("#893d35") } else { rgb("#334957") }, label))
#let solution-panel(body) = block(width: 100%, inset: 6pt, fill: rgb("#f3f6f7"), body)
#let rubric(body) = block(width: 100%)[评分 #box(width: 1fr, repeat(text(fill: luma(150))[·])) #body]
