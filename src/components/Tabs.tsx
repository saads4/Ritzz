"use client";

import { useState } from "react";
import { IconClose, IconDot } from "@/components/icons";

export interface OpenTab {
  id: string;
  name: string;
  dirty: boolean;
}

interface TabsProps {
  tabs: OpenTab[];
  activeId: string | null;
  onSelect: (id: string) => void;
  onClose: (id: string) => void;
}

export default function Tabs({ tabs, activeId, onSelect, onClose }: TabsProps) {
  if (tabs.length === 0) {
    return (
      <div className="lab-label h-8 flex items-center px-3 border-b border-(--border-hairline) bg-(--surface-panel) shrink-0">
        No file open
      </div>
    );
  }

  return (
    <div className="h-8 flex items-stretch border-b border-(--border-hairline) overflow-x-auto bg-(--surface-void) shrink-0">
      {tabs.map((tab) => (
        <Tab
          key={tab.id}
          tab={tab}
          isActive={tab.id === activeId}
          onSelect={() => onSelect(tab.id)}
          onClose={() => onClose(tab.id)}
        />
      ))}
    </div>
  );
}

function Tab({
  tab,
  isActive,
  onSelect,
  onClose,
}: {
  tab: OpenTab;
  isActive: boolean;
  onSelect: () => void;
  onClose: () => void;
}) {
  const [hoveringClose, setHoveringClose] = useState(false);

  return (
    <div
      onClick={onSelect}
      role="tab"
      aria-selected={isActive}
      className={`relative flex items-center gap-2 px-3 text-[12.5px] border-r border-(--border-hairline) cursor-default whitespace-nowrap transition ${
        isActive
          ? "bg-(--surface-editor) text-(--text-primary)"
          : "text-(--text-tertiary) hover:bg-white/[.03] hover:text-(--text-secondary)"
      }`}
    >
      {isActive && <span className="absolute left-0 right-0 top-0 h-[2px] bg-(--accent)" />}
      <span className="lab-mono truncate max-w-[160px]">{tab.name}</span>

      {/* Mac document-proxy convention: a dot for unsaved changes that becomes
          the close control on hover, instead of a permanent x + separate dot. */}
      <button
        title={tab.dirty ? "Unsaved — click to close without saving" : "Close"}
        aria-label={`Close ${tab.name}`}
        onMouseEnter={() => setHoveringClose(true)}
        onMouseLeave={() => setHoveringClose(false)}
        onClick={(e) => {
          e.stopPropagation();
          onClose();
        }}
        className="flex items-center justify-center w-4 h-4 rounded-full shrink-0 hover:bg-white/10 hover:text-(--accent-stop)"
      >
        {tab.dirty && !hoveringClose ? (
          <IconDot className="w-2.5 h-2.5" />
        ) : (
          <IconClose className="w-2.5 h-2.5" />
        )}
      </button>
    </div>
  );
}
