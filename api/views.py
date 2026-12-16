from rest_framework import viewsets, permissions, status
from rest_framework.response import Response
from rest_framework.decorators import api_view, permission_classes
from django.db.models import Exists, OuterRef
from userauth.models import Like, Post
from userauth.privacy import visible_to
from userauth.signup import SignupError, begin_signup, finish_signup, resend_signup, signup_ticket
from .serializers import UserSerializer, ProfileSerializer, PostSerializer
from .permissions import IsPostAuthorOrReadOnly

class PostViewSet(viewsets.ModelViewSet):
    queryset = Post.objects.select_related('user').order_by('-created_AT', '-pk')
    serializer_class = PostSerializer
    permission_classes = [IsPostAuthorOrReadOnly]

    def get_queryset(self):
        posts = visible_to(super().get_queryset(), self.request.user, 'user_id')
        if self.request.user.is_authenticated:
            likes = Like.objects.filter(post_id=OuterRef('pk'), user=self.request.user)
            posts = posts.annotate(viewer_liked=Exists(likes))
        return posts

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def register_user(request):
    try:
        pending = begin_signup(request.data.get('username'), request.data.get('email'),
                               request.data.get('password'), request.META.get('REMOTE_ADDR'))
    except SignupError as exc:
        return Response({'error': str(exc)}, status=exc.status)
    return Response({'message': 'Verification code sent.', 'ticket': signup_ticket(pending)},
                    status=status.HTTP_202_ACCEPTED)


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def verify_registration(request):
    try:
        finish_signup(request.data.get('ticket'), request.data.get('code'))
    except SignupError as exc:
        return Response({'error': str(exc)}, status=exc.status)
    return Response({'message': 'User created successfully!'}, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def resend_registration(request):
    try:
        resend_signup(request.data.get('ticket'), request.META.get('REMOTE_ADDR'))
    except SignupError as exc:
        return Response({'error': str(exc)}, status=exc.status)
    return Response({'message': 'Verification code sent.'}, status=status.HTTP_202_ACCEPTED)
