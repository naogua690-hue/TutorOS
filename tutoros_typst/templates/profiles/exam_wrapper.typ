#import "../../vendor/exam_zh_next/src/lib.typ": exam, choices, fillin
#import "../base/typography.typ": *
#let exam-wrapper(title, paper-size, binding, size, margins: auto, body) = {
  show: exam.with(title: title, page: (size: paper-size, margin: margins, show-foot: true, foot: "第;页 / 共;页"),
    mode: sys.inputs.at("exam-mode", default: "student"),
    sealline: (enable: binding),
    font: (serif: serif, sans: sans, kai: serif, fangsong: serif, latin: none, math: math-font, size: size))
  show: typography
  body
}
#let section-title(body) = block(sticky: true, above: 1em, below: 0.5em, text(font: sans, weight: "bold", size: 1.12em, body))
