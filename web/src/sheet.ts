/** The sheet to show once a question has been answered. A first answer closes that question's own sheet: it is
 *  finished, and the plan's Home (what is ready, "Send N to builders") is behind it. A sheet the owner opened
 *  meanwhile for another task stays. */
export function sheetAfterAnswer(selected: string | null, answered: string): string | null {
  return selected === answered ? null : selected
}
