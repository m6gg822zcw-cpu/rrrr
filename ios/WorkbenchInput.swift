import SwiftUI
import UIKit

// The native editor owns the live text. No 64k String binding and no text
// measurement pass on every poll, keystroke, or IME composition update.
@MainActor
final class WorkbenchInput: ObservableObject {
    @Published private(set) var band = 0
    private(set) var generation: UInt64 = 0
    private weak var editor: UITextView?
    private var suspended = ""

    var isEmpty: Bool { band == 0 }
    var snapshot: String { editor?.text ?? suspended }
    var rows: Int { max(1, band) }

    fileprivate func attach(_ view: UITextView) {
        let text = snapshot
        editor = view
        view.text = text
        suspended = ""
    }

    fileprivate func detach(_ view: UITextView) {
        guard editor === view else { return }
        suspended = view.text ?? ""
        editor = nil
    }

    func replace(with text: String) {
        generation &+= 1
        if let editor {
            // A session switch must also discard the previous undo stack.
            editor.undoManager?.removeAllActions(withTarget: editor)
            editor.text = text
        } else {
            suspended = text
        }
        setBand(text.utf16.count, sample: text)
    }

    fileprivate func isCurrent(_ view: UITextView) -> Bool { editor === view }

    fileprivate func changed(_ view: UITextView) {
        guard isCurrent(view) else { return }
        generation &+= 1
        let count = view.textStorage.length
        setBand(count, sample: count > 80 ? "" : (view.text ?? ""))
    }

    private func setBand(_ length: Int, sample: String) {
        let next: Int
        if length == 0 { next = 0 }
        else if length > 80 { next = 5 }
        else {
            let breaks = sample.utf8.reduce(0) { $1 == 10 ? $0 + 1 : $0 }
            next = min(5, max(1 + breaks, 1 + length / 20))
        }
        if next != band { band = next }
    }

    // Python's len(str) counts Unicode scalars. Keep all leading/trailing
    // whitespace in legitimate code blocks and never cut a prompt to fit.
    static func valid(_ text: String) async -> Bool {
        await Task.detached(priority: .userInitiated) {
            guard !text.isEmpty, text.utf8.count <= 256_000,
                  text.unicodeScalars.count <= 64_000 else { return false }
            let whitespace = CharacterSet.whitespacesAndNewlines
            return text.unicodeScalars.contains { !whitespace.contains($0) }
        }.value
    }

    #if targetEnvironment(simulator) && YUNDU_NAVIGATION_TEST
    var mounted: Bool { editor?.window != nil }

    func simulateEdit(_ text: String) {
        guard let editor else { return }
        editor.text = text
        editor.delegate?.textViewDidChange?(editor)
    }
    #endif
}

@MainActor
struct WorkbenchEditor: UIViewRepresentable {
    let input: WorkbenchInput
    let hint: String
    let busy: Bool
    @Binding var editing: Bool

    func makeCoordinator() -> Coordinator { Coordinator(input: input, editing: $editing) }

    func makeUIView(context: Context) -> UITextView {
        let view = UITextView()
        view.backgroundColor = .clear
        view.textColor = .white
        view.font = .preferredFont(forTextStyle: .body)
        view.adjustsFontForContentSizeCategory = true
        view.textContainerInset = UIEdgeInsets(top: 4, left: 0, bottom: 4, right: 0)
        view.textContainer.lineFragmentPadding = 0
        view.isScrollEnabled = true
        view.keyboardDismissMode = .interactive
        view.autocorrectionType = .no
        view.autocapitalizationType = .none
        view.spellCheckingType = .no
        view.smartQuotesType = .no
        view.smartDashesType = .no
        view.smartInsertDeleteType = .no
        view.accessibilityIdentifier = "workbench.prompt"
        view.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        input.attach(view)
        view.delegate = context.coordinator
        return view
    }

    func updateUIView(_ view: UITextView, context: Context) {
        let coordinator = context.coordinator
        coordinator.editing = $editing
        if view.accessibilityLabel != hint { view.accessibilityLabel = hint }
        if view.isEditable == busy { view.isEditable = !busy }
        let wantsFocus = editing && !busy
        guard view.isFirstResponder != wantsFocus else { return }
        DispatchQueue.main.async { [weak view, weak coordinator] in
            guard let view, let coordinator, coordinator.input.isCurrent(view) else { return }
            if coordinator.editing.wrappedValue && view.isEditable && view.window != nil {
                if !view.isFirstResponder { view.becomeFirstResponder() }
            } else if view.isFirstResponder {
                view.resignFirstResponder()
            }
        }
    }

    static func dismantleUIView(_ view: UITextView, coordinator: Coordinator) {
        coordinator.input.detach(view)
        view.delegate = nil
    }

    @MainActor
    final class Coordinator: NSObject, UITextViewDelegate {
        let input: WorkbenchInput
        var editing: Binding<Bool>

        init(input: WorkbenchInput, editing: Binding<Bool>) {
            self.input = input
            self.editing = editing
        }

        func textViewDidChange(_ textView: UITextView) { input.changed(textView) }
        func textViewDidBeginEditing(_ textView: UITextView) { syncFocus(textView) }
        func textViewDidEndEditing(_ textView: UITextView) { syncFocus(textView) }

        private func syncFocus(_ view: UITextView) {
            DispatchQueue.main.async { [weak view, weak self] in
                guard let self, let view, self.input.isCurrent(view) else { return }
                let active = view.isFirstResponder
                if self.editing.wrappedValue != active { self.editing.wrappedValue = active }
            }
        }
    }
}

// A separate native scroll viewport avoids sizing an entire pasted command
// inside the SwiftUI transcript. The complete text remains selectable.
@MainActor
struct CommandReader: UIViewRepresentable {
    let text: String

    func makeUIView(context: Context) -> UITextView {
        let view = UITextView()
        view.isEditable = false
        view.isSelectable = true
        view.isScrollEnabled = true
        view.backgroundColor = .clear
        view.textColor = .white
        view.font = .preferredFont(forTextStyle: .body)
        view.adjustsFontForContentSizeCategory = true
        view.textContainer.lineFragmentPadding = 0
        view.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        return view
    }

    func updateUIView(_ view: UITextView, context: Context) {
        if context.coordinator.value != text {
            context.coordinator.value = text
            view.text = text
            view.setContentOffset(.zero, animated: false)
        }
    }

    final class Coordinator { var value: String? }
    func makeCoordinator() -> Coordinator { Coordinator() }
}
