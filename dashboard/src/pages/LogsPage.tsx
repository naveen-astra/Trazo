import EventFeedPage from "./EventFeedPage";

export default function LogsPage() {
  return (
    <EventFeedPage
      kind="sdk.diagnostic"
      title="Logs"
      subtitle="What the recorder reports about itself"
      emptyMessage="Nothing to report, which is the healthy case. The recorder writes here only when something goes wrong, such as dropped events."
    />
  );
}
