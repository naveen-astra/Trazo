import EventFeedPage from "./EventFeedPage";

export default function TracesPage() {
  return (
    <EventFeedPage
      title="Traces"
      subtitle="The newest 200 events, all projects"
      emptyMessage="No events recorded yet."
    />
  );
}
