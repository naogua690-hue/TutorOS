import React from "react";
import katex from "katex";
import "katex/dist/katex.css";

export function Formula({children}) {
  const text=String(children??"");
  return text.split(/(\$[^$\n]+\$)/g).map((part,i)=>{
    if (!/^\$[^$]+\$$/.test(part)) return part;
    return <span key={i} className="formula" dangerouslySetInnerHTML={{__html:katex.renderToString(part.slice(1,-1),{throwOnError:false,trust:false,output:"htmlAndMathml"})}}/>;
  });
}
