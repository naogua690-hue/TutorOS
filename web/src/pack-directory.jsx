import React from "react";
import "./pack-directory.css";

function groupsForBook(titles, disciplines) {
  const groups = new Map();
  titles.forEach((title, index) => {
    const group = disciplines?.[index] || "全部单元";
    if (!groups.has(group)) groups.set(group, []);
    const prefix = group + " · ";
    groups.get(group).push({index, title: title.startsWith(prefix) ? title.slice(prefix.length) : title});
  });
  return [...groups];
}

function priceRange(low, high, rates) {
  const input = rates?.input_per_million_cny, output = rates?.output_per_million_cny;
  if (input == null || output == null) return "";
  // Only total tokens are available before generation. Bound the estimate using both configured rates.
  const money = value => "¥" + (value / 1_000_000).toLocaleString("zh-CN", {
    minimumFractionDigits: 2, maximumFractionDigits: 4
  });
  return "，预估 " + money(low * Math.min(input, output)) + "–" + money(high * Math.max(input, output));
}

function estimateText(tier, selected, estimates, rates) {
  if (tier === "light") {
    return "生成目录与教学规范，约 2,000–5,000 Token，1–3 分钟" + priceRange(2000, 5000, rates) + "。";
  }
  if (!selected.length) return "勾选单元后可查看本批用量。";
  const batch = tier === "standard" ? selected.slice(0, 3) : selected;
  const rows = batch.map(([book, index]) => estimates[book][index][tier]);
  const total = key => rows.reduce((sum, row) => sum + row[key], 0);
  const low = total("token_min"), high = total("token_max");
  const head = selected.length > batch.length ? "已选 " + selected.length + " 个单元，首批按勾选顺序生成前 3 个"
    : "本批 " + batch.length + " 个单元";
  if (!high) return head + "，现有知识卡和题目已足够。";
  return head + "，需补 " + total("cards") + " 张知识卡、" + total("questions") + " 道题。"
    + "补充材料约 " + low.toLocaleString("zh-CN") + "–" + high.toLocaleString("zh-CN") + " Token，"
    + total("minute_min") + "–" + total("minute_max") + " 分钟" + priceRange(low, high, rates) + "。";
}

export function PackDirectory({directory, tier, selected, onChange, rates}) {
  const books = Object.entries(directory?.books ?? {});
  const all = books.flatMap(([book, units]) => units.map((_, index) => [book, index]));
  const chosen = selected ?? (tier === "standard" ? all.slice(0, 3) : all);
  const light = tier === "light";
  const message = !light && !all.length
    ? (directory ? "本机暂无该目录。可粘贴教材目录，生成后核对单元和预估用量。" : "查看目录后，按所选单元预估本批用量。")
    : estimateText(tier, chosen, directory?.estimates, rates);
  return <div className="pack-directory">
    {books.map(([book, units]) => <fieldset key={book} className="pack-units-fieldset">
      <legend>{book}（共 {units.length} 单元）</legend>
      {groupsForBook(units, directory.disciplines?.[book]).map(([name, entries]) => (
        <div key={name} className="pack-unit-group" role="group" aria-label={name}>
          <div className="pack-unit-group-head"><strong>{name}</strong><small>{entries.length} 单元</small></div>
          <div className="pack-unit-grid">
            {entries.map(({index, title}) => {
              if (light) return <span className="pack-unit-title" key={index}>{title}</span>;
              const matches = ([b, i]) => b === book && i === index;
              return <label key={index} className="pack-unit-item">
                <input type="checkbox" checked={chosen.some(matches)}
                  onChange={e => onChange(e.target.checked ? [...chosen, [book, index]] : chosen.filter(pair => !matches(pair)))}/>
                <span>{title}</span>
              </label>;
            })}
          </div>
        </div>
      ))}
    </fieldset>)}
    <p className="pack-estimate" role="status" aria-atomic="true">{message}</p>
  </div>;
}
