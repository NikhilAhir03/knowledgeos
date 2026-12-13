import { AuthFrame } from "@/components/auth-frame";
import { LoginForm } from "@/components/auth-forms";

export const metadata = { title: "Sign in | KnowledgeOS" };

export default function LoginPage() {
  return (
    <AuthFrame title="Sign in">
      <LoginForm />
    </AuthFrame>
  );
}
