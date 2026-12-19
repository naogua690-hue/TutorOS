import type {ReactElement} from "react";

type BatchItem = {seq_no:number; result_json:Record<string,unknown>};
export function batchRequest(url:string, body:{papers:object[]}):Promise<{job_id:string}>;
export function BatchJobProgressPanel(props:{
  jobId:string;
  renderOutput:(item:BatchItem,jobId:string)=>ReactElement;
  onMissing?:(id:string)=>void;
}):ReactElement | null;
export function ExamOutputs(props:{item:BatchItem;jobId:string}):ReactElement;
