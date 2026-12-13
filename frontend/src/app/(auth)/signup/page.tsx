import { AuthFrame } from "@/components/auth-frame";
import { SignupForm } from "@/components/auth-forms";

export const metadata = { title: "Create an organization | KnowledgeOS" };

export default function SignupPage() {
  return (
    <AuthFrame title="Create an organization">
      <SignupForm />
    </AuthFrame>
  );
}
