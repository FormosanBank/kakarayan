import {useRef} from "react";

import {PageIntro} from "../components/Layout";
import {LookupKindToggle} from "../components/LookupKindToggle";
import {SearchTool, type LookupKind} from "../components/SearchTool";
import {useI18n} from "../i18n";
import {useSearchParams} from "../routing";
import type {AppData} from "../types";

export function Lookup({data}: {data: AppData}) {
  const {tx} = useI18n();
  const [params, setParams] = useSearchParams();
  const requestedKind = params.get("type");
  const draftRef = useRef("");
  const kind: LookupKind = requestedKind === "sentences" ? "sentences" : "dictionary";

  function selectKind(nextKind: LookupKind) {
    if (nextKind === kind) return;
    const nextParams = new URLSearchParams(params);
    nextParams.set("type", nextKind);
    nextParams.delete("mode");
    nextParams.delete("record");
    if (draftRef.current.trim()) nextParams.set("q", draftRef.current.trim());
    setParams(nextParams);
  }

  return (
    <div className="page-wrap page-wrap--wide lookup-page">
      <PageIntro title={tx("Dictionary and sentences", "單詞釋義與語境例句")} />
      <LookupKindToggle kind={kind} onChange={selectKind} />
      <div id="lookup-results">
        <SearchTool key={kind} data={data} kind={kind} draftRef={draftRef} />
      </div>
    </div>
  );
}
